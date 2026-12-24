"""Text that is part of a date: a month (Apr 2026), a quarter, a year, a day
without a year (25-Apr) and a time of day. Steps that take a month, sort or
compare read them all; what isn't known is said."""
import pandas as pd
import pytest

from flograph.core import dates
from flograph.core.dates import (
    as_time, moment, one, only_days, periods, span, to_dates, without_year,
)
from flograph.core.script import compile_run

from tests.conftest import FakeContext

APRIL, DECEMBER = pd.Timestamp(2026, 4, 1), pd.Timestamp(2025, 12, 1)


def run(registry, name, table, **settings):
    spec = registry.get(f"flograph.{name}")
    ctx = FakeContext({**spec.default_params(), **settings})
    port = spec.inputs[0].name
    return compile_run(spec.source, name)(ctx, **{port: table}), ctx


def C(cells):
    return pd.DataFrame({"c": cells, "n": range(1, len(cells) + 1)})


MONTHS = [["Apr 2026", "Dec 2025"], ["April 2026", "december 2025"],
          ["Apr-26", "Dec-25"], ["04/2026", "12/2025"], ["04.2026", "12.2025"],
          ["2026-04", "2025-12"], ["2026 Apr", "2025 Dec"],
          ["Apr'26", "Dec\u201925"], [" Apr-26", "Dec-25 "]]
ALL = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()


@pytest.mark.parametrize("cells", MONTHS)
def test_a_month_is_its_first_day(cells):
    column = pd.Series(cells)
    assert to_dates(column, "c").tolist() == [APRIL, DECEMBER]
    if cells[0] != "2026-04":           # that one is in order as it stands
        assert as_time(column, "c").tolist() == [APRIL, DECEMBER]


@pytest.mark.parametrize("cells", MONTHS)
def test_months_in_steps(registry, cells):
    table = C(cells + [cells[0]])
    out, _ = run(registry, "transform.date_part", table, column="c",
                 part="month", extra_parts="year\nquarter")
    assert out["c.month"].tolist() == [4, 12, 4]
    assert out["c.year"].tolist() == [2026, 2025, 2026]
    assert out["c.quarter"].tolist() == [2, 4, 2]
    out, _ = run(registry, "transform.sort", table, by="c")
    assert out["n"].tolist() == [2, 1, 3]
    out, _ = run(registry, "transform.convert_types", table, columns="c",
                 to="datetime")
    assert out["c"].tolist() == [APRIL, DECEMBER, APRIL]


@pytest.mark.parametrize("cells, days", [
    (["Jan 02", "Jan 31", "Feb 01"], True), (["Dec 30", "Jan 01"], True),
    (["Jan 24", "Jan 25", "Jan 26"], True), (["Apr 25", "Apr 3"], True),
    (["Jan-02", "Jan-31"], True), (["Jan-24", "Jan-25", "Jan-26"], False),
    (["Jan 24", "Feb 24", "Jan 25"], False), (["Apr 26", "Dec 25"], True),
    (["Apr-26", "Dec-25"], False), (["Dec 25", "Jan 26"], False),
    (["Jan 31", "Feb 28", "Mar 31", "Apr 30"], True),
    (["Jan-31", "Feb-28", "Mar-31", "Apr-30"], True),
    (["Apr 18", "May 26", "Aug 25", "Dec 25"], True),
    (["Oct 25", "Nov 25", "Dec 25", "Jan 26"], False),
    (["Apr 26", "Jan 2002"], False), (["April 26"], True), (["April-26"], False),
    (["Apr 02", "Apr 31"], False),
    # April 3 is a day, and so are the others
    (["Apr 25", "May 25", "Apr 3"], True),
    (["Apr 25", "May 25", "Jun 25", "April 3rd"], True),
    ([f"Mar-{day:02}" for day in range(1, 11)], True),
    ([f"{m} {day}" for m in ("Apr", "May") for day in range(10, 21)], True),
    (["Mar 12", "Mar 14", "Apr 12", "Apr 14"], True),
    (["Jun 14", "Jul 14", "Aug 18"], True),
    ([f"{day:%b %d}" for day in pd.date_range("2026-01-01", "2026-12-31")],
     True),
    # twenty years of months
    ([f"{m} {year:02}" for year in range(5, 25) for m in ALL], False),
    ([f"{m}-{year:02}" for year in range(5, 25) for m in ALL], False)])
def test_a_month_with_two_figures(registry, cells, days):
    """Jan 02 beside Jan 31 is a day, and its year isn't known."""
    column = pd.Series(cells)
    assert (without_year(column) is not None) is days
    assert to_dates(column, "c").isna().all() == days
    out, ctx = run(registry, "transform.date_part", C(cells), column="c",
                   part="month")
    assert out["c.month"].tolist() == [
        "JanFebMarAprMayJunJulAugSepOctNovDec".index(c[:3]) // 3 + 1
        for c in cells]
    if days:
        with pytest.raises(ValueError, match="without a year"):
            run(registry, "transform.date_part", C(cells), column="c",
                part="year")


@pytest.mark.parametrize("cells", [
    ["1.2500", "2.1000", "1.1000"], ["1.2050", "2.1975"],       # rates
    ["01-1000", "02-1000", "10-1500"], ["10-2045", "13-2045"],  # code
    ["2008/09", "2009/10", "2010/11", "2011/12"], ["2009/10"],  # tax years
    ["12-05", "13-05"], ["2026-13", "2026-12"],
    ["MAR0100", "DEC0200"], ["MAR1234", "DEC4500"],             # parts
    ["MAR12", "DEC45", "JAN80", "MAY07"], ["12H45", "9H05"]])
def test_what_only_looks_like_a_month(registry, cells):
    column = pd.Series(cells)
    assert periods(cells) == {} and as_time(column, "c") is None
    assert run(registry, "transform.sort", C(cells), by="c")[0][
        "c"].tolist() == sorted(cells)


def test_one_text_is_a_date_only_when_it_is_a_whole_day():
    for text in ("Apr 2026", "Apr-26", "04/2026", "Q1 2026", "2026", "1.2500",
                 "Dec 25", "2026-13"):
        assert one(text) is None and moment(text) is None, text
    assert one("2026-04") == pd.Timestamp(2026, 4, 1)
    for text in ("14:30 25/04/2026", "2:30 PM 25/04/2026", "25/04/2026 14h30",
                 "14:30:00 2026-04-25", "14h30 25/04/2026",
                 "14:30 on 25/04/2026", "14:30:00.000 25/04/2026"):
        assert one(text) == pd.Timestamp(2026, 4, 25, 14, 30), text
    assert one("2pm 25/04/2026") == pd.Timestamp(2026, 4, 25, 14)


@pytest.mark.parametrize("cells, days", [
    (["25/04/2026", "2026-04-26 10:00", None, "n/a", ""], True),
    (["25/04/2026", "TBC"], False), (["Jan 2026", "Feb 2026"], False),
    (["Q1 2026"], False), (["9:30"], False), (["25-Apr"], False),
    (["", None], False), (["North"], False)])
def test_a_column_of_days_and_nothing_else(cells, days):
    assert only_days(pd.Series(cells, dtype=object)) is days


def test_an_odd_cell_among_times_is_named(registry):
    out, ctx = run(registry, "transform.sort",
                   C(["9:30", "10:15", "TBC", "8:05"]), by="c")
    assert out["c"].tolist() == ["8:05", "9:30", "10:15", "TBC"]
    assert "1 of 4 values in 'c' can't be read as a time, such as 'TBC'" in \
        ctx.losses[0]
    out, ctx = run(registry, "transform.sort",
                   C(["Jan 2026", "2026", "Dec 2025", "Q1 2026"]), by="c")
    assert out["c"].tolist()[0] == "Dec 2025" and not ctx.losses


def test_a_weekday_in_front_of_a_day_without_a_year():
    for cells in (["Thu 8 Jan", "Sun 1 Feb"], ["Thursday, Jan 8", "Sun Feb 1"]):
        kind, days = without_year(pd.Series(cells))
        assert kind == "day" and days.dt.month.tolist() == [1, 2]
        assert as_time(pd.Series(cells), "c") is None
    assert without_year(pd.Series(["Thu 14:30", "Fri 9:30"])) is None


def test_quarters_and_years(registry):
    for cells in (["2026-Q2", "2025-Q4"], ["Q2 2026", "Q4 2025"],
                  ["2026Q2", "2025Q4"], ["2Q2026", "4Q2025"],
                  ["2Q26", "4Q25"]):
        assert to_dates(pd.Series(cells), "c").tolist() == [
            APRIL, pd.Timestamp(2025, 10, 1)]
        assert run(registry, "transform.sort", C(cells), by="c")[0][
            "n"].tolist() == [2, 1]
    assert [str(t)[:10] for t in span("Q2 2026")] == ["2026-04-01",
                                                      "2026-07-01"]
    years = pd.Series(["2026", "2024", "TBC"])
    assert to_dates(years, "c").dt.year.tolist()[:2] == [2026, 2024]
    # among other numbers it is only a number
    assert to_dates(pd.Series(["2026", "320"]), "c").isna().all()


@pytest.mark.parametrize("cells, part, right", [
    (["25-Apr", "24-Dec"], "month", [4, 12]),
    (["25-Apr", "24-Dec"], "day", [25, 24]),
    (["April 3", "April 25"], "day", [3, 25]),      # not April of 2025
    (["April", "December"], "month", [4, 12]),
    (["Apr", "Dec", "n/a"], "quarter", [2, 4, None]),
    (["14:30", "9:05"], "hour", [14, 9]),
    (["2pm", "12 am"], "hour", [14, 0]),
    (["14h30", "9h05"], "hour", [14, 9]),
    (["Dec 23 14:05:22", "Dec 24 09:00:00"], "hour", [14, 9]),      # a log's
    (["Dec 23 14:05:22", "3-Jan 9:00"], "day", [23, 3]),
    (["9:30", "TBC", "24:00", "10:15"], "hour", [9, None, None, 10]),
    (["25-Apr", "3-May", "TBC"], "month", [4, 5, None]),
    (["Apr", "May", "Total"], "month", [4, 5, None]),
    (["01:30:07", "23:59:00"], "second", [7, 0])])
def test_a_part_without_a_year(registry, cells, part, right):
    out, ctx = run(registry, "transform.date_part", C(cells), column="c",
                   part=part)
    assert [None if pd.isna(v) else v for v in out[f"c.{part}"]] == right
    assert len(ctx.losses) == (None in right)


@pytest.mark.parametrize("cells, settings", [
    (["25-Apr", "24-Dec"], {"part": "year"}),
    (["25-Apr", "24-Dec"], {"part": "day name"}),
    (["April", "December"], {"part": "day"}),
    (["14:30", "9:05"], {"part": "month"}),
    (["Dec 23 14:05:22"], {"part": "year"}),
    (["25-Apr", "24-Dec"], {"part": "month", "label_format": "%Y-%m"})])
def test_what_a_part_of_a_date_cannot_say(registry, cells, settings):
    with pytest.raises(ValueError, match=f"without a.*'{cells[0]}'"):
        run(registry, "transform.date_part", C(cells), column="c", **settings)
    out, _ = run(registry, "transform.date_part", C(["25-Apr"]), column="c",
                 part="month", label_format="%b")
    assert out["c.month.label"].tolist() == ["Apr"]


def test_times_go_by_the_clock(registry):
    out, ctx = run(registry, "transform.sort",
                   C(["9:30", "10:15", "8:05"]), by="c")
    assert out["c"].tolist() == ["8:05", "9:30", "10:15"]
    assert not getattr(ctx, "losses", [])


@pytest.mark.parametrize("cells", [      # each from the shortest
    ["16:45", "22:30", "37:30", "40:00"], ["8:15", "37:30", "112:00"],
    ["16:45:00", "37:30:00", "40:00:00.5"], ["0:58:33", "1:02:10", "25:10:00"],
    ["8:00", "16:00", "24:00"], ["04:05", "12:45", "31:20", "59:10"]])
@pytest.mark.parametrize("dtype", [object, "category"])
def test_a_length_of_time_goes_by_its_length(registry, cells, dtype):
    table = C(pd.Series(cells[::-1] + [None], dtype=dtype))
    out, ctx = run(registry, "transform.sort", table, by="c")
    assert out["c"].tolist()[:-1] == cells and pd.isna(out["c"].iloc[-1])
    for name, how, want in (("viz.card", "Max", -1), ("viz.card", "Min", 0),
                            ("viz.sparkline_card", "Max", -1)):
        out, card = run(registry, name, table, column="c", aggregation=how)
        assert out["value"] == cells[want] and not card.losses
    out, _ = run(registry, "transform.window_function", table,
                 function="rank", order_by="c")
    assert out["rank"].tolist()[:-1] == [*range(len(cells), 0, -1)]
    out, _ = run(registry, "transform.group_by", table.assign(g="x"), by="g",
                 values="c", agg="max")
    assert out["c"].tolist() == cells[-1:] and not ctx.losses


def test_a_word_among_lengths_of_time_is_set_aside(registry):
    out, ctx = run(registry, "transform.sort",
                   C(["112:00", "TBC", "8:15", "n/a", "37:30"]), by="c")
    assert out["c"].tolist()[:3] == ["8:15", "37:30", "112:00"]
    [line] = ctx.losses
    assert "1 of 5 values in 'c' can't be read as a length of time, such as " \
        "'TBC'" in line and "Put a length of time there" in line


@pytest.mark.parametrize("cells", [
    ["60:40", "40:60", "100:0"], ["25:21", "102:98"],       # shares, scores
    ["45:10", "58:33", "1:02:10"],                  # minutes, or hours?
    ["37:30", "North", "South"], ["37:30", "40", "95"]])
def test_what_is_no_length_of_time_stays_as_it_was(cells):
    assert as_time(pd.Series(cells), "c") is None


def test_days_without_a_year_say_so():
    said = []

    class Ctx:
        lost = staticmethod(said.append)

    assert as_time(pd.Series(["TBC", "25-Apr", "24-Dec"]), "c", Ctx) is None
    assert len(said) == 1 and "without a year, such as '25-Apr'" in said[0]
    assert to_dates(pd.Series(["25-Apr", "24-Dec"]), "c", Ctx).isna().all()
    assert "needs its year" in said[1]


@pytest.mark.parametrize("cells", [["North", "South"], ["Mark 25", "Jo 3"],
                                   ["Q1", "Q2"], ["Week 5"], ["31 April"],
                                   ["10-20", "0-10"], ["12 kg", "5 kg"]])
def test_other_words_are_none_of_these(cells):
    column = pd.Series(cells)
    assert without_year(column) is None and as_time(column, "c") is None
    assert to_dates(column, "c").isna().all()


@pytest.mark.parametrize("cells, said", [
    (["Jan 24", "Feb 24", "Jan 25"], True), (["Apr-26", "Dec-25"], True),
    (["Jan 2024", "Feb 2024"], False), (["Jan 24", "Feb 2024"], False),
    (["Apr'26"], False), (["Apr 45", "Dec 88", "Jan 62"], False)])
def test_months_that_could_be_days_are_said(registry, cells, said):
    for name, settings in (("sort", {"by": "c"}), ("date_part", {
            "column": "c", "part": "month"}), ("convert_types", {
            "columns": "c", "to": "datetime"})):
        _out, ctx = run(registry, f"transform.{name}", C(cells), **settings)
        assert [f"'{cells[0]}' is" in line for line in ctx.logs
                if "read as months" in line] == [True] * said
        assert not ctx.losses


@pytest.mark.parametrize("cells", [
    ["2026-04-25 9:05", "2026-04-25 10:00"],
    ["2026-04-25 10:00 AM", "2026-04-25 09:05 PM"]])
def test_the_year_first_is_not_always_in_order(cells):
    times = as_time(pd.Series(cells[::-1]), "c")
    assert times.is_monotonic_decreasing
    assert as_time(pd.Series(["2026-04-25 09:05", "2026-04-25 10:00"]),
                   "c") is None


# ------------------------------------------------- times and years converted

def _convert(registry, cells, **settings):
    out, ctx = run(registry, "transform.convert_types", C(cells), columns="c",
                   to="datetime", **settings)
    return out["c"], ctx


@pytest.mark.parametrize("kind", [object, "str", "string", "category"])
def test_times_convert_to_one_day(registry, kind):
    came, ctx = _convert(registry, pd.Series(["9:30", "8:15", None],
                                             dtype=kind))
    left, _ = _convert(registry, pd.Series(["17:00", "4:45 pm", None],
                                           dtype=kind))
    assert ((left - came).dt.total_seconds() / 3600).tolist()[:2] == [7.5, 8.5]
    assert came[0] == pd.Timestamp(2000, 1, 1, 9, 30) and pd.isna(came[2])
    assert "times without a date, so they go on 1 January 2000" in ctx.logs[0]
    assert not ctx.losses


def test_an_odd_cell_among_times_to_convert(registry):
    cells = ["9:30", "Closed", "10:15"]
    with pytest.raises(ValueError, match="1 of 3 values in 'c' can't be read "
                                         "as times, such as 'Closed'"):
        _convert(registry, cells)
    out, ctx = _convert(registry, cells, on_error="set missing")
    assert out.isna().tolist() == [False, True, False]
    assert len(ctx.losses) == 1 and "'Closed'" in ctx.losses[0]


@pytest.mark.parametrize("cells, pattern", [
    (["25-Apr", "24-Dec"], None), (["April", "May"], None),
    (["Apr 26", "Dec 25"], "%b %y"), (["April 26"], "%B %y")])
def test_what_has_no_year_is_told_so(registry, cells, pattern):
    with pytest.raises(ValueError, match="A date needs its year") as stop:
        _convert(registry, cells)
    if pattern is None:
        assert "Custom pattern" not in str(stop.value)
        return
    assert f"Custom pattern {pattern}." in str(stop.value)
    out, _ = _convert(registry, cells, date_format="custom...",
                      custom_format=pattern)
    assert out[0] == APRIL


@pytest.mark.parametrize("cells", [[2024, 2026], [2024.0, None, 2026.0]])
def test_years_that_are_numbers_convert_as_told(registry, cells):
    with pytest.raises(ValueError, match="Custom pattern %Y"):
        _convert(registry, cells)
    with pytest.raises(dates.NotDates, match="Custom pattern %Y") as stop:
        run(registry, "transform.period_comparison", C(cells), date_column="c",
            measure="n", period="year")
    table = run(registry, "transform.convert_types", C(cells),
                **stop.value.fix["params"])[0].dropna()
    assert table["c"].dt.year.tolist() == [2024, 2026]


# --------------------------------------------------------- a million of them

STAMPS = ["%d/%m/%Y %H:%M:%S", "%d/%m/%Y %H:%M", "%d %b %Y %H:%M:%S",
          "%d/%m/%Y %I:%M %p", "%Y-%m-%d %H:%M:%S", "%d-%m-%Y, %H:%M:%S.%f",
          "%d/%m/%YT%H:%M:%S", "%d/%m/%Y %H:%M:%S+01:00", "%H:%M %d/%m/%Y"]


@pytest.mark.parametrize("order", [dates.DAY, dates.MONTH])
@pytest.mark.parametrize("form", STAMPS)
@pytest.mark.parametrize("odd", [
    [], ["TBC", "", None, "2026"], ["3/4/2026 9:05"], ["25/13/2026 10:00"],
    ["25/04/2026 25:00", "31/02/2026 9:00"], ["04/25/2026 10:00"],
    ["13/04/2026 10:00Z"], ["April 2026", pd.Timestamp(2026, 4, 3)]])
def test_many_are_read_as_one_by_one(monkeypatch, order, form, odd):
    times = pd.Series(pd.date_range("2026-01-02 09:05", periods=9,
                                    freq="31h7min5s"))
    column = pd.Series([*times.dt.strftime(form), *odd], dtype=object)
    asked = {}
    for many in (0, 10 ** 9):
        monkeypatch.setattr(dates, "_MANY", many)
        for reader in (to_dates, as_time):
            ctx = FakeContext({})
            with dates.using(order):
                try:
                    got = reader(column, "c", ctx)
                    got = got if got is None else got.map(str).tolist()
                except ValueError as exc:
                    got = str(exc), getattr(exc, "fix", None)
            asked.setdefault(reader, []).append((got, ctx.losses, ctx.logs))
    for quick, slow in asked.values():
        assert quick == slow


@pytest.mark.parametrize("form", STAMPS[:7])
def test_what_repeats_is_read_once(monkeypatch, form):
    """5,000 different times are on 27 days: only the days are read."""
    column = pd.Series(pd.date_range("2026-01-02", periods=5000,
                                     freq="7min43s").strftime(form))
    read = []
    monkeypatch.setattr(dates, "_both", lambda text, both=dates._both: (
        read.append(text), both(text))[1])
    assert to_dates(column, "c").notna().all() and only_days(column)
    as_time(column, "c")
    assert len(read) < 1500
