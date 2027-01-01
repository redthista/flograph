"""`flograph.launch`: the command that starts this same flograph again, for a
schedule and for a run in a process of its own. What a desktop shortcut starts
is in test_desktop_shortcut.py.

The processes here are real ones, and all they are asked for is the version.
"""
import os
import subprocess
import sys
import types
from pathlib import Path

import pytest

import flograph
from flograph import launch, schedules
from flograph.version import running_version

ROOT = Path(__file__).resolve().parent.parent
FILE = os.path.abspath("a b.json")
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def start(argv, folder, **env):
    """Run it as Windows or cron would: from another folder, and without what
    a terminal has set."""
    clean = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    return subprocess.run(argv, cwd=folder, env={**clean, **env},
                          capture_output=True, text=True, encoding="utf-8",
                          creationflags=NO_WINDOW)


@pytest.fixture
def trapped(tmp_path):
    """A folder with files named like Python's own, as a flow's may have."""
    for name in ("random", "email", "queue", "select", "token", "json"):
        (tmp_path / f"{name}.py").write_text("raise SystemExit('trapped')")
    return tmp_path


class TestRunLaunch:

    def test_an_installed_one(self):
        found = launch.run_launch(FILE, probe=lambda _: True,
                                  main_module=types.SimpleNamespace())
        assert found.argv == [launch.python_exe(), "-P", "-m", "flograph",
                              "run", "--schedule", FILE]
        # not the flow's folder: with one that has moved, nothing would start
        assert found.workdir == str(Path(launch.python_exe()).parent)
        assert found.kind == "module"

    def test_the_whole_path_of_the_schedule(self, tmp_path, monkeypatch):
        """Windows starts it in another folder than this one, and the user
        folder can be given as `set FLOGRAPH_USER_DIR=userdata`."""
        monkeypatch.chdir(tmp_path)
        monkeypatch.setenv("FLOGRAPH_USER_DIR", "userdata")
        file = schedules.path_of("3f2a91bc")
        found = launch.run_launch(file, probe=lambda _: True,
                                  main_module=types.SimpleNamespace())
        assert found.argv[-1] == str(
            tmp_path / "userdata" / "schedules" / "3f2a91bc.json")

    def test_a_one_file_bundle(self, tmp_path):
        bundle = tmp_path / "flograph_onefile_9.9.9.py"
        bundle.write_text("# bundle\n")
        found = launch.run_launch(
            FILE, main_module=types.SimpleNamespace(
                _BUNDLE_B64="…", __file__=str(bundle)))
        assert found.argv == [launch.python_exe(), "-P", str(bundle.resolve()),
                              "run", "--schedule", FILE]
        assert found.kind == "onefile"

    def test_a_checkout_that_is_not_installed(self, trapped):
        found = launch.run_launch(FILE, probe=lambda _: False,
                                  main_module=types.SimpleNamespace())
        assert found.argv[2:] == [str(ROOT / "main.py"), "run", "--schedule",
                                  FILE]
        done = start([sys.executable, *found.argv[1:3], "--version"], trapped)
        assert done.stdout.startswith("flograph "), done.stderr


def test_what_lies_beside_the_flow_comes_last(trapped):
    """A step finds its prices.py, and nobody the random.py."""
    (trapped / "prices.py").write_text("")
    done = start([sys.executable, "-P", "-c",
                  "import sys; sys.path.insert(0, sys.argv[1]);"
                  "from flograph.cli import main; before = len(sys.path);"
                  "main(['--version']); main(['--version']);"
                  "import prices, queue, token;"
                  "print(len(sys.path) - before); print(sys.path[-1])",
                  str(ROOT / "src")], trapped)
    assert done.returncode == 0, done.stderr
    assert done.stdout.splitlines()[-2] == "1"
    assert Path(done.stdout.splitlines()[-1]).samefile(trapped)


def test_python_that_has_the_folder_first_is_left_alone(trapped):
    done = start([sys.executable, "-c",
                  "import sys; sys.path.append(sys.argv[1]);"
                  "from flograph.cli import main; before = list(sys.path);"
                  "main(['--version']); print(sys.path == before)",
                  str(ROOT / "src")], ROOT, PYTHONSAFEPATH="")
    assert done.stdout.splitlines()[-1:] == ["True"], done.stderr


def test_main_py_starts_the_flograph_beside_it(tmp_path):
    """Whichever is installed, and also when none is."""
    done = start([sys.executable, "-P", "-c",
                  "import runpy, sys; runpy.run_path(sys.argv[1], run_name='x');"
                  "import flograph; print(flograph.__file__)",
                  str(ROOT / "main.py")], tmp_path)
    assert done.returncode == 0, done.stderr
    assert Path(done.stdout.strip()).samefile(
        ROOT / "src" / "flograph" / "__init__.py")


class TestImportable:

    def test_another_flograph_than_this_one_is_not_it(
            self, tmp_path, monkeypatch):
        other = tmp_path / "flograph" / "__init__.py"
        other.parent.mkdir()
        other.write_text("")
        monkeypatch.setattr(flograph, "__file__", str(other))
        assert not launch.module_importable()
        # nor when it lies in the folder this process happens to be in
        monkeypatch.chdir(tmp_path)
        assert not launch.module_importable()

    def test_the_installed_one_is(self, tmp_path, monkeypatch):
        found = start([sys.executable, "-P", "-c",
                       "import flograph; print(flograph.__file__)"], tmp_path)
        if found.returncode:
            pytest.skip("no flograph is installed where these tests run")
        monkeypatch.setattr(flograph, "__file__", found.stdout.strip())
        assert launch.module_importable()


class TestRunCommand:

    def test_it_starts(self, trapped):
        done = start(launch.run_command("--version"), trapped)
        assert done.returncode == 0, done.stderr
        assert done.stdout.strip() == f"flograph {running_version('unknown')}"

    def test_it_is_the_code_of_this_process(self, tmp_path, monkeypatch):
        """Wherever that is: the folder a one-file bundle has unpacked itself
        to, or a checkout beside an installed one."""
        package = tmp_path / "unpacked" / "flograph"
        package.mkdir(parents=True)
        (package / "__init__.py").write_text("")
        (package / "__main__.py").write_text(
            "import sys\ndef main():\n    print('mine', sys.argv[1:])")
        monkeypatch.setattr(flograph, "__file__", str(package / "__init__.py"))
        done = start(launch.run_command("run", "a b.flograph", "--var",
                                        'who=O"Neil & co\\'), tmp_path)
        assert done.stdout.strip() == (
            "mine ['run', 'a b.flograph', '--var', 'who=O\"Neil & co\\\\']")

    def test_the_program_with_a_console_even_from_the_one_without(
            self, tmp_path, monkeypatch):
        for name in ("python.exe", "pythonw.exe"):
            (tmp_path / name).write_text("")
        monkeypatch.setattr(sys, "platform", "win32")
        for name in ("python.exe", "pythonw.exe"):
            monkeypatch.setattr(sys, "executable", str(tmp_path / name))
            assert launch.run_command()[0] == str(tmp_path / "python.exe")
            assert launch.python_exe() == str(tmp_path / "pythonw.exe")
        # an environment without the second program
        (tmp_path / "pythonw.exe").unlink()
        monkeypatch.setattr(sys, "executable", str(tmp_path / "python.exe"))
        assert launch.python_exe() == str(tmp_path / "python.exe")


@pytest.mark.parametrize("args, found", [
    (["run", "a.flograph"], True), (["--version"], True), ([], True),
    (["open", "a.flograph"], False), (["a.flograph"], False),
    (["check", "a.flograph"], False),
    (["open", "elsewhere/a.flograph"], True)])
def test_not_what_lies_beside_a_flow_that_is_about_to_be_opened(
        trapped, args, found):
    """Its folder is looked in once the flow is open, and `flograph run` has
    been told to run it."""
    done = start([sys.executable, "-P", "-c",
                  "import sys; sys.path.insert(0, sys.argv[1]);"
                  "from flograph.cli import _find_what_lies_here;"
                  "_find_what_lies_here(sys.argv[2:]);"
                  "import random, os; print(os.getcwd() in sys.path)",
                  str(ROOT / "src"), *args], trapped)
    assert done.stdout.split() == [str(found)], done.stderr
