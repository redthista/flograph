"""Which flows flograph opens without a question, and what it goes by
(flograph.allowed)."""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from flograph import allowed, opening
from flograph.core import container, recovery
from flograph.core.graph import GraphError

HOUR = 3600


class Settings(dict):
    """As much of QSettings as is asked for."""

    def value(self, name, default=None):
        return self.get(name, default)

    allKeys = dict.keys
    contains = dict.__contains__


@pytest.fixture(autouse=True)
def asks(monkeypatch, tmp_path):
    """flograph asks, with a list of its own that is empty, and the test's
    folder is on a disk of this PC."""
    monkeypatch.delenv("FLOGRAPH_ASK")
    monkeypatch.setenv("FLOGRAPH_USER_DIR", str(tmp_path / "user"))
    monkeypatch.setattr(allowed, "_disk", lambda path: allowed._HERE)
    monkeypatch.setattr(allowed, "_PATIENCE_S", 60)     # for a busy machine


@pytest.fixture
def clock(monkeypatch):
    """Put the clock of flograph on or back by this many seconds."""
    def put(seconds):
        monkeypatch.setattr(allowed, "time", SimpleNamespace(
            time=lambda: time.time() + seconds))
    return put


def flow(path, text="one", result=b"a result", with_sum=True, files=()):
    """A project as flograph writes it, with one step."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    step = {"id": "a", "type": "flograph.io.table", "label": text}
    listed = {}
    with container.BundleWriter(path) as writer:
        if files:
            import base64
            from flograph.core.managed_folder import FILES_PARAM
            step["params"] = {FILES_PARAM: {
                name: base64.b64encode(data).decode() for name, data in files}}
        writer.write_project({"graph": {"nodes": [step]}})
        if result is not None:
            with writer.open_blob("a") as blob:
                blob.write(result)
            listed["a"] = {"sha256": hashlib.sha256(result).hexdigest()} \
                if with_sum else {}
        writer.write_manifest({"nodes": listed})
        writer.commit()
    return str(path)


def known(path):
    return allowed.known(allowed.look(str(path)))


def say_yes(path):
    return allowed.saved(str(path), container.stamp(path))


def save_here(path, **kwargs):
    flow(path, **kwargs)
    assert allowed.saved(str(path), container.stamp(path))
    return str(path)


def used_before(settings=None):
    allowed.begin(Settings({"window_geometry": "x"} if settings is None
                           else settings))


# ----------------------------------------------------------- the switch

def test_it_asks_unless_it_is_switched_off(monkeypatch):
    assert allowed.is_on(True) and not allowed.is_on(False)
    monkeypatch.setenv("FLOGRAPH_ASK", "OFF")
    assert not allowed.is_on(True)


def test_with_asking_switched_off_for_this_pc_nothing_is_written(
        monkeypatch, tmp_path):
    monkeypatch.setenv("FLOGRAPH_ASK", "off")
    path = save_here(tmp_path / "mine.flograph")
    used_before()
    assert say_yes(path)
    assert not (tmp_path / "user").exists()


# ----------------------------------------------------- what is not asked about

def test_a_flow_from_somewhere_else_is_asked_about_once(tmp_path):
    path = flow(tmp_path / "from anna.flograph")
    assert not known(path)
    assert say_yes(path)
    assert known(path) == allowed.PLACE
    flow(path, "changed by Anna")
    assert known(path) == allowed.PLACE


def test_what_is_saved_here_is_known(tmp_path):
    path = save_here(tmp_path / "mine.flograph")
    assert known(path) == allowed.PLACE
    assert allowed.saved(path, None)        # a stamp nobody took
    assert known(path) == allowed.PLACE


def test_a_copy_of_ones_own_flow_is_known_by_what_is_in_it(tmp_path):
    mine = save_here(tmp_path / "mine.flograph")
    copy = tmp_path / "elsewhere" / "by another name.flograph"
    copy.parent.mkdir()
    shutil.copy(mine, copy)
    assert known(copy) == allowed.CONTENT
    flow(copy, "somebody changed it")
    assert not known(copy)


@pytest.mark.parametrize("what", ["a result without a sum", "one not listed",
                                  "results beside it", "another file in it"])
def test_a_copy_is_not_known_where_its_list_does_not_answer_for_all_of_it(
        tmp_path, what):
    kept = [("notes.txt", b"notes")] if "file" in what else ()
    mine = save_here(tmp_path / "mine.flograph", files=kept,
                     with_sum=what != "a result without a sum")
    copy = tmp_path / "copy.flograph"
    shutil.copy(mine, copy)
    if what == "one not listed":
        with zipfile.ZipFile(copy, "a") as archive:
            archive.writestr(container.blob_member("b"), b"another")
    elif what == "results beside it":
        (tmp_path / "copy.flograph.cache").mkdir()
    elif what == "another file in it":
        with zipfile.ZipFile(mine) as old, zipfile.ZipFile(copy, "w") as new:
            for name in old.namelist():
                data = old.read(name)
                new.writestr(name, b"other notes" if name.startswith("assets/")
                             else data)
    assert not known(copy)


@pytest.mark.parametrize("name", [
    "rates.py", "Rates.PYW", "rates.pyc", "rates.cp311-win_amd64.pyd",
    "rates.so", "helpers/rates.py", "helpers/more/rates.py"])
def test_a_copy_is_asked_about_where_python_files_lie_beside_it(
        tmp_path, name):
    """What is in the flow says nothing of them, and its steps find them."""
    mine = save_here(tmp_path / "mine" / "mine.flograph")
    copy = tmp_path / "sent" / "mine.flograph"
    module = copy.parent / name
    for path in (module, tmp_path / "mine" / name):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"")
    shutil.copy(mine, copy)
    assert not known(copy)
    assert [*allowed.what_lies_beside(str(copy)).files] == [
        os.path.normpath(name)]
    assert known(mine) == allowed.PLACE
    allowed.set_folders([str(copy.parent)])
    assert known(copy) == allowed.FOLDER
    allowed.set_folders([])
    module.unlink()
    assert known(copy) == allowed.CONTENT


def test_what_python_can_not_import_beside_a_copy(tmp_path):
    mine = save_here(tmp_path / "mine.flograph")
    copy = tmp_path / "copied" / "mine.flograph"
    for name in ("notes.txt", ".venv/lib/rates.py", "rates.py.txt",
                 "__pycache__/rates.cpython-311.pyc", "data/2026/in.csv"):
        path = copy.parent / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"")
    shutil.copy(mine, copy)
    assert known(copy) == allowed.CONTENT


def test_a_copy_among_very_many_files(tmp_path):
    """Of data, which no step can import."""
    mine = save_here(tmp_path / "mine.flograph")
    folder = tmp_path / "Documents"
    (folder / "2026").mkdir(parents=True)
    for number in range(2100):
        (folder / "2026" / f"{number}.csv").touch()
    assert known(shutil.copy(mine, folder)) == allowed.CONTENT


def _slow_folders(monkeypatch, seconds):
    """Each look into a folder takes so long by the clock."""
    now, real = [0.0], os.scandir

    def scandir(path):
        now[0] += seconds
        return real(path)
    monkeypatch.setattr(allowed, "os", SimpleNamespace(
        **{name: getattr(os, name) for name in dir(os)
           if name != "scandir"}, scandir=scandir))
    monkeypatch.setattr(allowed, "time", SimpleNamespace(
        monotonic=lambda: now[0], time=time.time))
    monkeypatch.setattr(allowed, "_PATIENCE_S", 1.0)


@pytest.mark.parametrize("empty", [False, True])
def test_a_copy_among_more_folders_than_there_is_time_for(
        tmp_path, monkeypatch, empty):
    """Nobody waits until all of them were looked at. Then one is asked."""
    mine = save_here(tmp_path / "mine.flograph")
    folder = tmp_path / "Downloads"
    for number in range(8):
        (folder / f"d{number}").mkdir(parents=True)
        if not empty:
            (folder / f"d{number}" / "in.csv").touch()
    copy = shutil.copy(mine, folder)
    _slow_folders(monkeypatch, 0.1)
    assert known(copy) == allowed.CONTENT
    _slow_folders(monkeypatch, 0.2)
    assert not known(copy)
    assert allowed.what_lies_beside(copy) == allowed.Beside(all=False)
    # what is nearest to the flow is looked at first
    (folder / "d0" / "rates.py").touch()
    assert [*allowed.what_lies_beside(copy).files] == [
        os.path.join("d0", "rates.py")]


def test_what_is_news_of_what_lies_beside():
    one, other = {"a.py": (1, 1)}, {"a.py": (1, 2)}
    beside = allowed.Beside
    assert not beside(one).is_news(beside(one))
    assert not beside().is_news(beside(one))        # it is gone
    assert beside(other).is_news(beside(one))
    assert beside({**one, "b.py": (1, 1)}).is_news(beside(one))
    # who was told that there may be more isn't asked again for that
    assert not beside({**one, "b.py": (1, 1)}).is_news(beside(one, all=False))
    assert beside(other).is_news(beside(one, all=False))


def test_a_file_that_can_be_no_copy_is_not_read(tmp_path, monkeypatch):
    """Neither the results nor the files kept in it, which can be big: this
    is asked while the window waits."""
    mine = save_here(tmp_path / "mine.flograph", files=[("a.txt", b"notes")])
    copy = shutil.copy(mine, tmp_path / "copy.flograph")
    read, real = [], container.BundleReader.read_bytes
    monkeypatch.setattr(container.BundleReader, "read_bytes", lambda self, m: (
        read.append(m), real(self, m))[1])
    assert not known(flow(tmp_path / "theirs.flograph", "another" * 50))
    assert read == []
    assert known(copy) == allowed.CONTENT
    assert set(read) == {container.PROJECT_MEMBER, container.MANIFEST_MEMBER}
    read.clear()
    monkeypatch.setattr(allowed, "MOST", 20)
    assert not known(copy)
    assert read == []


def test_another_kept_file_under_the_name_of_the_first(tmp_path):
    """The name says what is in it, and whoever loads the flow looks."""
    from flograph.core import NodeRegistry, serialization
    mine = save_here(tmp_path / "mine.flograph", files=[("a.txt", b"notes")])
    path = tmp_path / "copy.flograph"
    with zipfile.ZipFile(mine) as old, zipfile.ZipFile(path, "w") as new:
        for name in old.namelist():
            new.writestr(name, b"other" if name.startswith("assets/")
                         else old.read(name))
    registry = NodeRegistry()
    registry.load_builtins()
    with pytest.raises(GraphError, match="a.txt"):
        serialization.load(path, registry)


def test_files_kept_in_a_flow_go_with_a_copy_of_it(tmp_path):
    mine = save_here(tmp_path / "mine.flograph",
                     files=[("notes.txt", b"notes")])
    copy = tmp_path / "copy.flograph"
    shutil.copy(mine, copy)
    assert known(copy) == allowed.CONTENT


def test_an_exported_flow_is_known_where_it_was_put_and_not_elsewhere(
        tmp_path):
    path = tmp_path / "steps.flowf"
    path.write_text(json.dumps({"graph": {"nodes": []}}))
    allowed.saved(str(path), container.stamp(path))
    assert known(path) == allowed.PLACE
    assert not known(shutil.copy(path, tmp_path / "other.flowf"))


def test_a_folder_that_is_allowed(tmp_path):
    folder = tmp_path / "Sales" / "Reports"
    path = flow(folder / "2026" / "from anna.flograph")
    beside = flow(tmp_path / "Sales" / "Reports old" / "x.flograph")
    assert allowed.folders() == []
    assert allowed.set_folders([str(folder)])
    assert allowed.folders() == [str(folder)]
    assert known(path) == allowed.FOLDER
    assert not known(beside)
    allowed.set_folders([])
    assert not known(path)


def test_flographs_own_examples_and_copies_of_unsaved_work(tmp_path):
    example = next(Path(allowed.__file__).with_name("templates").glob(
        "*.flograph"))
    assert known(example) == allowed.OURS
    assert known(flow(recovery.recovery_dir() / "x.flograph")) == allowed.OURS


def test_the_examples_of_a_pack(tmp_path, monkeypatch):
    from flograph.core import packs
    pack = SimpleNamespace(examples_dir=tmp_path / "pack" / "examples")
    monkeypatch.setattr(packs, "loaded_packs", lambda: [pack])
    assert known(flow(pack.examples_dir / "x.flograph")) == allowed.OURS
    assert not known(flow(tmp_path / "pack" / "x.flograph"))


def test_a_file_that_is_no_flow_is_for_whoever_opens_it(tmp_path):
    with pytest.raises(OSError):
        allowed.look(str(tmp_path / "gone.flograph"))
    book = tmp_path / "book.xlsx"
    book.write_bytes(b"PK\x03\x04 and so on")
    with pytest.raises(opening.NotAFlow):
        known(book)


def test_a_damaged_flow_is_asked_about(tmp_path):
    path = flow(tmp_path / "x.flograph")
    data = Path(path).read_bytes()
    Path(path).write_bytes(data[:len(data) // 2])
    assert not known(path)


# ------------------------------------------------------------- downloads

@pytest.fixture
def downloaded(monkeypatch):
    """The files that carry the mark of a download."""
    marked = set()
    monkeypatch.setattr(allowed, "_is_downloaded", lambda path: Path(
        path).name in marked)
    return marked


def test_each_download_is_asked_about_once(tmp_path, downloaded):
    path = flow(tmp_path / "flow.flograph")
    downloaded.add("flow.flograph")
    assert not known(path)
    say_yes(path)
    assert known(path) == allowed.PLACE
    flow(path, "the next one, under the same name")
    assert not known(path)
    save_here(path, text="mine now")
    assert known(path)


def test_ones_own_flow_sent_back_as_it_was(tmp_path, downloaded):
    mine = save_here(tmp_path / "mine.flograph")
    back = shutil.copy(mine, tmp_path / "back.flograph")
    downloaded.add("back.flograph")
    assert known(back) == allowed.CONTENT


def test_a_download_is_not_from_before_unless_it_was_open_then(
        tmp_path, downloaded, clock):
    opened = flow(tmp_path / "opened.flograph")
    lay_there = flow(tmp_path / "lay there.flograph")
    downloaded.update(["opened.flograph", "lay there.flograph"])
    clock(HOUR)
    used_before({"recent_files": [opened]})
    assert known(opened) == allowed.PLACE
    assert not known(lay_there)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows marks downloads")
@pytest.mark.parametrize("zone, marked", [(3, True), (4, True), (2, False)])
def test_the_mark_that_windows_gives(tmp_path, zone, marked):
    path = flow(tmp_path / "x.flograph")
    assert not allowed.look(path).downloaded
    try:
        with open(f"{path}:Zone.Identifier", "w") as mark:
            mark.write(f"[ZoneTransfer]\nZoneId={zone}\n")
    except OSError:
        pytest.skip("this disk keeps no marks")
    assert allowed.look(path).downloaded is marked


# ------------------------------------------------------- the day it began

def test_what_was_here_before_that_day(tmp_path, clock):
    path = flow(tmp_path / "old.flograph")
    clock(HOUR)
    used_before()
    assert known(path) == allowed.BEFORE
    # changed since, by nobody who said so
    later = time.time() + 2 * HOUR
    os.utime(path, (later, later))
    assert not known(path)


def test_an_old_date_alone_is_not_enough(tmp_path, clock):
    clock(-HOUR)
    used_before()
    path = flow(tmp_path / "copied today.flograph")
    long_ago = time.time() - 400 * 24 * HOUR
    os.utime(path, (long_ago, long_ago))
    assert not known(path)


@pytest.mark.parametrize("where", [allowed._CARRIED, allowed._AWAY])
def test_the_day_counts_for_disks_of_this_pc_alone(tmp_path, clock, where,
                                                   monkeypatch):
    path = flow(tmp_path / "old.flograph")
    clock(HOUR)
    used_before()
    monkeypatch.setattr(allowed, "_disk", lambda path: where)
    assert not known(path)


def test_where_flograph_is_new_there_is_no_such_day(tmp_path, clock):
    path = flow(tmp_path / "old.flograph")
    clock(HOUR)
    used_before({})
    assert not known(path)
    clock(2 * HOUR)
    used_before()                       # and it doesn't get one later
    assert not known(path)


def test_the_day_is_written_once(tmp_path, clock):
    # Windows dates a file by a clock that lags up to 16 ms behind Python's
    clock(-HOUR)
    used_before()
    clock(2 * HOUR)
    used_before()
    path = flow(tmp_path / "new.flograph")
    assert not known(path)


def test_the_flows_flograph_remembers_go_on_the_list(tmp_path, monkeypatch):
    """They can be on a drive that doesn't answer: nobody looks at them."""
    share = tmp_path / "share"
    names = ["recent", "favourite", "page", "scheduled"]
    monkeypatch.setattr(allowed, "_scheduled",
                        lambda: [str(share / "scheduled.flograph")])
    page = (share / "page.flograph").as_posix().lstrip("/")
    used_before({"recent_files": str(share / "recent.flograph"),
                 "favorite_workflows": [str(share / "favourite.flograph")],
                 f"active_page/{page}": "d"})
    monkeypatch.setattr(allowed, "_disk", lambda path: allowed._AWAY)
    for name in names:
        assert known(flow(share / f"{name}.flograph")) == allowed.PLACE, name
    assert not known(flow(share / "other.flograph"))


def test_the_flows_of_schedules(tmp_path):
    from flograph import schedules
    schedule = schedules.new(str(tmp_path / "x.flograph"),
                             schedules.When("daily", 7, 0))
    schedules.save(schedule)
    assert allowed._scheduled() == [str(tmp_path / "x.flograph")]


@pytest.mark.skipif(sys.platform != "win32", reason="Windows' paths")
def test_a_shared_folder_in_the_name_of_a_setting():
    assert allowed._from_key("C:/x/y.flograph") == "C:/x/y.flograph"
    assert allowed._from_key("server/x/y.flograph") == "//server/x/y.flograph"


def test_a_stick_that_was_known_before(tmp_path, clock, monkeypatch):
    """What was on it then is known, and not what came since."""
    monkeypatch.setattr(allowed, "_disk", lambda path: allowed._CARRIED)
    path = flow(tmp_path / "x.flograph")
    clock(HOUR)
    used_before({"recent_files": [path]})
    assert known(path) == allowed.PLACE
    later = time.time() + 2 * HOUR
    os.utime(path, (later, later))
    assert not known(path)


@pytest.mark.skipif(sys.platform != "win32",
                    reason="elsewhere a stick has its name in the path")
def test_another_stick_in_the_same_socket(tmp_path, monkeypatch):
    monkeypatch.setattr(allowed, "_disk", lambda path: allowed._CARRIED)
    path = save_here(tmp_path / "x.flograph")
    flow(path, "changed at home, on the same stick")
    assert known(path) == allowed.PLACE
    stat = os.stat
    monkeypatch.setattr(allowed.os, "stat", lambda path, *a, **k: _on_disk(
        stat(path, *a, **k), 77))
    assert not known(path)


def _on_disk(info, number):
    return SimpleNamespace(
        st_size=info.st_size, st_mtime_ns=info.st_mtime_ns, st_dev=number,
        st_ctime=info.st_ctime,
        st_birthtime=getattr(info, "st_birthtime", info.st_ctime))


# --------------------------------------------------------------- the list

def _list(tmp_path):
    return tmp_path / "user" / "allowed_flows.jsonl"


def test_saving_again_and_again_does_not_push_others_out(tmp_path,
                                                         monkeypatch):
    monkeypatch.setattr(allowed, "_LONG", 20_000)
    monkeypatch.setattr(allowed, "_KEPT", 10)
    used_before()
    allowed.set_folders([str(tmp_path / "a folder")])
    old = save_here(tmp_path / "old.flograph")
    busy = flow(tmp_path / "busy.flograph")
    for turn in range(300):
        assert allowed.saved(busy, container.Stamp(turn, turn, f"{turn}." * 9))
    assert _list(tmp_path).stat().st_size < 25_000
    assert known(old) == allowed.PLACE
    assert allowed.folders() == [str(tmp_path / "a folder")]
    assert allowed._noted().since


def test_a_save_that_changes_nothing_adds_no_line(tmp_path):
    path = save_here(tmp_path / "x.flograph")
    before = _list(tmp_path).read_bytes()
    allowed.saved(path, container.stamp(path))
    say_yes(path)
    assert _list(tmp_path).read_bytes() == before


def test_a_line_that_was_cut_short(tmp_path):
    first = save_here(tmp_path / "first.flograph")
    with open(_list(tmp_path), "a") as file:
        file.write('\n{"path": "cut sho')
    second = save_here(tmp_path / "second.flograph")
    assert known(first) and known(second)


def test_a_list_that_cannot_be_kept(tmp_path):
    """A folder of that name stands in for a disk that refuses."""
    path = flow(tmp_path / "x.flograph")
    assert allowed.can_keep_a_list()
    _list(tmp_path).unlink()
    _list(tmp_path).mkdir()
    assert not allowed.can_keep_a_list()
    used_before()
    assert say_yes(path) is False
    assert allowed.saved(path, container.stamp(path)) is False
    assert allowed.set_folders([str(tmp_path)]) is False
    assert not known(path)


# ------------------------------------------------------------- the disk

@pytest.mark.skipif(sys.platform != "win32", reason="asks Windows")
def test_windows_says_which_disk_a_file_is_on(monkeypatch):
    monkeypatch.undo()
    assert allowed._disk(os.path.expanduser("~")) == allowed._HERE
    assert allowed._disk(r"\\server\share\x.flograph") == allowed._AWAY


# ------------------------------------------- what the code of a flow may find

@pytest.fixture
def paths(monkeypatch, tmp_path):
    """Python's path, and the modules, as they were; and a folder to be in."""
    monkeypatch.setattr(sys, "path", list(sys.path))
    for name, value in (("_beside", ""), ("_here", ""), ("_put", ()),
                        ("_were", set()), ("_already", frozenset())):
        monkeypatch.setattr(allowed, name, value)
    modules = set(sys.modules)
    here = tmp_path / "here"
    here.mkdir()
    monkeypatch.chdir(here)
    yield here
    for name in set(sys.modules) - modules:
        if name.startswith("beside_a_flow"):
            del sys.modules[name]


def _safe_path(monkeypatch, on=True):
    monkeypatch.setattr(allowed, "sys", SimpleNamespace(
        path=sys.path, modules=sys.modules, platform=sys.platform,
        flags=SimpleNamespace(safe_path=on)))


def test_the_folder_flograph_is_started_in_comes_last(paths, monkeypatch):
    _safe_path(monkeypatch)
    allowed.find_here()
    assert sys.path[-1] == str(paths)
    allowed.hide(str(paths.parent))
    assert sys.path[-1] == str(paths)
    allowed.hide(str(paths))
    assert str(paths) not in sys.path


def test_not_where_a_flow_lies_that_was_named(paths, monkeypatch):
    _safe_path(monkeypatch)
    allowed.find_here(but=[str(paths)])
    assert str(paths) not in sys.path
    # nor by Python's own doing: `python -m flograph FILE`
    _safe_path(monkeypatch, False)
    for entry in ("", str(paths)):
        sys.path.insert(0, entry)
        allowed.find_here(but=[str(paths)])
        assert entry not in sys.path


def _nobody_looks(monkeypatch, folder=""):
    """At the disk with this folder: it is on a PC that doesn't answer."""
    real = os.path.realpath
    monkeypatch.setattr(os.path, "realpath", lambda path, **how: pytest.fail(
        f"looked at {path}") if str(path).startswith(folder)
        else real(path, **how))


def test_a_folder_with_the_same_name_is_the_same(paths, monkeypatch):
    _safe_path(monkeypatch)
    _nobody_looks(monkeypatch)
    allowed.find_here(but=[os.path.join(str(paths), ".")])
    assert str(paths) not in sys.path


@pytest.mark.skipif(sys.platform != "win32", reason="elsewhere a path doesn't "
                    "say which disk it is on")
@pytest.mark.parametrize("letter", [False, True])
def test_a_flow_on_a_pc_that_does_not_answer(paths, monkeypatch, letter):
    """flograph starts, and shows its window, before anybody waits for it."""
    _safe_path(monkeypatch)
    away = r"\\not-there.invalid\share\flows"
    if letter:                  # of a drive that isn't there
        away = next(f"{each}:\\flows" for each in "QXYZWVUTSRPONML"
                    if not os.path.exists(f"{each}:\\"))
    _nobody_looks(monkeypatch, away)
    allowed.find_here(but=[away])
    assert sys.path[-1] == str(paths)


def test_a_drive_that_is_away_when_the_next_flow_is_opened(
        paths, monkeypatch, tmp_path):
    first, second = tmp_path / "first", tmp_path / "second"
    first.mkdir(), second.mkdir()
    allowed.find_beside(str(first))
    _nobody_looks(monkeypatch, str(first))
    allowed.find_beside(str(second))
    assert sys.path[-1] == str(second)


def test_flographs_own_folder_stays(paths, monkeypatch):
    home = str(Path(allowed.__file__).parents[1])
    monkeypatch.chdir(home)
    sys.path.insert(0, home)
    allowed.hide(home)
    assert home in sys.path


def test_the_flows_own_folder_comes_before_that_one(paths, monkeypatch):
    _safe_path(monkeypatch)
    allowed.find_here()
    before = sys.path[:-1]
    mine, yours = str(paths.parent / "mine"), str(paths.parent / "yours")
    allowed.find_beside(mine)
    assert sys.path == [*before, mine, str(paths)]
    allowed.find_beside(yours)
    assert sys.path == [*before, yours, str(paths)]
    allowed.find_beside(str(paths))
    assert sys.path == [*before, str(paths)]
    allowed.hide(str(paths))            # it is the open flow's
    assert sys.path == [*before, str(paths)]


def test_a_flow_gets_what_lies_beside_it_and_not_beside_the_last_one(paths):
    for name in ("mine", "yours"):
        folder = paths.parent / name
        folder.mkdir()
        (folder / "beside_a_flow.py").write_text(f"WHOSE = {name!r}\n")
        (folder / "beside_a_flow_too").mkdir()
        (folder / "beside_a_flow_too" / "__init__.py").write_text("")
        (folder / "beside_a_flow_too" / "inner.py").write_text(
            f"WHOSE = {name!r}\n")
    for name in ("mine", "yours"):
        allowed.find_beside(str(paths.parent / name))
        import beside_a_flow
        from beside_a_flow_too import inner
        assert beside_a_flow.WHOSE == inner.WHOSE == name
        # and a flow that is saved elsewhere keeps what it has
        allowed.find_beside(str(paths), another=False)
        assert sys.modules["beside_a_flow"] is beside_a_flow


def test_it_needs_no_qt():
    done = subprocess.run(
        [sys.executable, "-c",
         "import sys, flograph.allowed; print([m for m in sys.modules "
         "if m.partition('.')[0] in ('PySide6', 'pandas')])"],
        capture_output=True, text=True, timeout=120)
    assert done.stdout.strip() == "[]", done.stderr
