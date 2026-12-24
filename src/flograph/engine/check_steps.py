"""Which steps may be run to see what an update changes, and why not the rest.

`engine.check` works steps out again behind the user's back, so one that
writes a file, sends a mail, costs money or gives another answer each time
must not be among them. Nothing about a step gives all of those away: SQL
Write has no file setting, and Row Sampling looks like any other step. So
this names what is safe, one built-in step at a time, and a step that is not
named does not run. tests/test_check.py fails for a new built-in step until
somebody has read its script and put it in one of these lists.

It can't be a mark in the script itself: the text of a script is part of what
its saved result is matched by, and one more line in it makes the step, and
all that is below it, run again in every project (as in `flograph.dated`).
"""
from __future__ import annotations

import functools
import re
import unicodedata
from pathlib import PurePath
from types import MappingProxyType
from typing import Any, Collection, Mapping, Optional

from flograph import dated, sources
from flograph.core.column_refs import (
    needs_backticks, segments, split_assignment)


def _ids(category: str, names: str) -> frozenset[str]:
    return frozenset(f"flograph.{category}.{name}" for name in names.split())


#: These work on what they are given and nothing else, give the same answer
#: each time, and leave nothing behind. The ones that can go by today's date
#: are here as well: `left_out` asks how this one is set.
RUNS: frozenset[str] = (
    _ids("input", "between_slider checklist choice colour date date_range "
         "date_time form_from_table input_panel multi_choice number slider "
         "text time toggle user_form")
    # what these two read is stored inside the flow
    | _ids("io", "managed_folder read_managed_file table")
    | _ids("ml", "correlation_matrix cross_validation feature_scaler "
           "kmeans_clustering label_encode model_evaluation one_hot_encode "
           "outlier_detection predict train_model train_test_split")
    | _ids("scripting", "flow_output")
    | _ids("transform", "apply_filters asof_join cohort_analysis "
           "complete_date_range concatenate conditional_column convert_types "
           "crosstab data_profile data_quality_gate date_arithmetic date_part "
           "diff_tables duplicate_filter explode_column expression fill "
           "filter_rows fuzzy_join group_by index_column join lookup_chooser "
           "merge_columns missing_values numeric_binning period_comparison "
           "pii_scan pivot promote_headers rename_columns replace_values "
           "sanitise_columns select_columns sort split_column statistics "
           "string_manipulation text_extract transpose unpivot "
           "window_function")
    | _ids("util", "action_button constant goto goto_from note page_links "
           "reroute variables")
    | _ids("viz", "alert_list bump_chart card chart_per_value "
           "chart_per_value_plotly filter_page gantt goal_card html_template "
           "markdown_wiki plain_english_summary plotly_style plotly_table "
           "report_card show_plot show_plotly show_table show_web slicer "
           "slope_chart sparkline_card status_light story table_spec "
           "table_style tile_map visual_style waffle"))

#: These write what they are given somewhere, and hand it straight on. So
#: their answer is known without running them.
HANDS_ON: frozenset[str] = (
    _ids("connect", "dataiku_upload sql_write")
    | _ids("io", "write_csv write_excel write_json write_parquet "
           "write_sqlite write_text"))

_WRITES = (_ids("automation", "draft_emails file_operations notify "
                "shell_command")
           | _ids("connect", "dataiku_action")
           | _ids("io", "save_report save_report_markdown watch_folder "
                  "write_excel_sheets write_icon"))
_ASKS = (_ids("ai", "llm_classify llm_enrich llm_extract")
         | _ids("connect", "dataiku_source duckdb_query http_request "
                "rest_paginate sql_query"))
#: These only read files, and may read them again if `engine.check` knows
#: that they are the ones the saved result is from: see `files_of`.
_READS_AGAIN = _ids("io", "read_csv read_csv_dict read_csv_folder read_excel "
                    "read_excel_folder read_file read_html read_json "
                    "read_parquet read_parquet_folder")
# The others not, even then. A query typed into Read SQLite can delete rows.
_READS = (_ids("automation", "wait_for_file")
          | _ids("input", "file_pick")
          | _READS_AGAIN
          | _ids("io", "list_files read_pdf read_pdf_folder read_sqlite "
                 "upload_managed_file"))
_WEB_LIBRARY = _ids("viz", "calendar_heatmap circle_pack mermaid "
                    "network_graph sankey_flow")
#: The empty ones are there to have code typed into them.
_OWN_CODE = _ids("scripting", "control_template node_template python_script "
                 "webview_template")

#: What is said of them, and of whatever else is not flograph's own.
OWN_CODE = "runs your own code"

RUN_FLOW = "flograph.scripting.run_flow"

#: These show a file, or what is stored in the flow: the setting that says.
_FILE_OR_NOT = {"flograph.viz.image": "path",
                "flograph.viz.pdf_viewer": "path",
                "flograph.viz.svg_template": "svg_file"}

#: What somebody types into these is worked out by pandas, and
#: `price.to_csv("x.csv")` is something pandas will do.
_FORMULAS = {"flograph.transform.expression": "expressions",
             "flograph.transform.filter_rows": "query"}

#: What a formula may ask of a column, and still be arithmetic. Only this can
#: be listed: there is no end to the ways to a file from anything else. So
#: nothing goes in here that takes a function, or the name of one, or a time
#: zone, which can be the path of a file.
_HARMLESS = "|".join("""
    abs add all any between ceil clip count cummax cummin cumprod cumsum diff
    div dt duplicated eq fillna floor floordiv ge gt isin isna isnull le lt
    mask max mean median min mod mul ne notna notnull nunique pct_change pow
    prod quantile rank replace round shift std str sub sum truediv var where
    capitalize casefold cat center contains endswith extract find findall
    fullmatch get isalnum isalpha isdecimal isdigit islower isnumeric isspace
    istitle isupper join len ljust lower lstrip match pad removeprefix
    removesuffix rfind rjust rsplit rstrip slice split startswith strip
    swapcase title upper zfill
    date day day_name day_of_week day_of_year dayofweek dayofyear days
    days_in_month hour is_leap_year is_month_end is_month_start
    is_quarter_end is_quarter_start is_year_end is_year_start isocalendar
    minute month month_name normalize quarter second seconds strftime time
    total_seconds week weekday year
    """.split())

#: What is more than arithmetic, in what `_outside_quotes` leaves of it.
_REACHES_OUT = re.compile(rf"""
    @ | (?<!\w)__                       # Python's own names, not a column
    | \.\s*(?!(?:{_HARMLESS}            # any other method...
              |[eE]\d*                 # (but 1.e5 is a number)
              |astype(?=\s*\(\s*'\s*\)))\b)[^\W\d]
    | :                                # ...a part of a list, or a function
    | (?<!\w)[rR]?[fFtT][rR]?['"]      # a text with code in it
    | ['"]{{2}}                          # one that goes on after its quote
    """, re.VERBOSE)
#: The ways to write a backtick inside a text. pandas reads some of a formula
#: a second time, and there one of these can end the text early.
_BACKTICK = re.compile(r"`|\\(?:x60|u0060|U00000060|140|N\{)")

#: This one asks a table for whatever its setting names, and in a file that
#: somebody has altered that can be `to_clipboard`.
_CALLS_ITS_SETTING = "flograph.transform.missing_values", "strategy"

_WRITES_AS_TYPED = re.compile(r"__|\.\s*(?:to_|tofile|dump)")

#: What code that sends something, or changes what is in a database, looks
#: like. Only a guess, as in `sources.may_write`: when in doubt, yes. A word
#: of SQL counts where a statement can begin, so not in a comment.
_SENDS = re.compile(
    r"""\b(?:smtplib|ftplib|telnetlib|paramiko|socket|win32com|comtypes|boto3
          |webbrowser|pyautogui|Dispatch|urlopen|HTTPS?Connection|sendmail
          |send_message)\b
      | \b(?:requests|httpx|aiohttp|urllib3)\b[\s\S]*
        \b(?:post|put|patch|delete|request|send)\(
      | \.(?:to_sql|commit|executemany)\(
      | (?im:(?:["';)]|^)\s*
             (?:(?:INSERT|REPLACE|MERGE)\s[^\n]{0,40}?\bINTO
               |UPDATE\s[\s\S]{1,80}?\sSET | DELETE\s+FROM | EXEC\s
               |(?:CREATE|DROP|ALTER|TRUNCATE)\s[^\n]{0,40}?
                \b(?:TABLE|VIEW|INDEX|SCHEMA|DATABASE))\b)
    """, re.VERBOSE)


def is_own_code(node, params: Mapping[str, Any]) -> bool:
    """Whether this step runs code that did not come with flograph, or was
    typed into it."""
    return (node.forked or not node.type_id.startswith("flograph.")
            or node.type_id in _OWN_CODE
            or any(map(_is_code, _formulas(node, params))))


def _formulas(node, params: Mapping[str, Any]) -> list[str]:
    """What pandas is given of what was typed into this step, taken from it
    as the step's own script does."""
    text = str(params.get(_FORMULAS.get(node.type_id, "")) or "")
    if node.type_id != "flograph.transform.expression":
        return [text.strip()]
    lines = [line.strip() for line in text.splitlines()]
    return [parts[1] for line in lines if not line.startswith("#")
            and (parts := split_assignment(line))]


@functools.lru_cache(maxsize=512)
def _is_code(formula: str) -> bool:
    """Whether this can do more than work out a value from the columns."""
    return (len(formula.splitlines()) > 1
            or any(quoted and chunk[0] != "`" and _BACKTICK.search(chunk)
                   for chunk, quoted in segments(formula))
            or _REACHES_OUT.search(_outside_quotes(formula)) is not None)


def _outside_quotes(formula: str) -> str:
    """The formula as Python will read it, with one quote for each text in
    it: `'` for a single word, `"` for any other."""
    def bare(chunk: str) -> str:
        inside = chunk[1:-1]
        if chunk[0] == "`":
            # pandas takes the backticks off a name that did not need them:
            # price.`to_csv` is price.to_csv, and so is price.to`_csv`
            return "_" if needs_backticks(inside) else inside
        return "'" if inside.isalnum() else '"'

    return unicodedata.normalize("NFKC", "".join(
        bare(chunk) if quoted else chunk for chunk, quoted in segments(formula)))


def may_write(node, params: Mapping[str, Any]) -> bool:
    """Whether this step, own code included, looks as if it writes files."""
    return sources.may_write(node, params) or any(
        _WRITES_AS_TYPED.search(_outside_quotes(formula))
        for formula in _formulas(node, params))


def may_send(node) -> bool:
    """Whether a step with own code looks as if it sends something, or
    changes a database. To run it for a check would do so once more."""
    return _SENDS.search(node.source) is not None


def left_out(node, params: Mapping[str, Any], wired: Collection[str] = (),
             ) -> Optional[tuple[str, str]]:
    """Why this step is not to be run, as `(kind, words)`, or None if it may
    be. The kinds are those of `check.Finding`; the words go after its name.

    `params` are its settings with every `${name}` filled in, and `wired` the
    inputs something is connected to. What only shows once it runs, like a
    wired "today", is for whoever runs it to ask (`sources.Reading`).
    """
    kind = node.type_id
    if node.spec.broken:
        return "unreadable", "can't be loaded here"
    if is_own_code(node, params):
        return "own-code", OWN_CODE
    if kind == RUN_FLOW:
        child = str(params.get("project") or "").strip()
        return "flow", (f"runs another flow: check {child or 'that'} "
                        f"by itself")
    if kind in _WRITES:
        return "outside", "writes or sends something outside flograph"
    if kind in _ASKS:
        return "outside", "asks a service or a database"
    if kind in _READS:
        return "file", "reads a file"
    if kind == "flograph.ai.llm_config":
        return "secret", "looks up a key on this computer"
    if kind == "flograph.util.as_of_stamp":
        return "date", "gives the time it ran"
    if kind in _FILE_OR_NOT:
        text = str(params.get(_FILE_OR_NOT[kind]) or "").strip()
        stored = text[:5].lower() == "data:" or len(text) > 1024
        if "source" in wired or (text and not stored):
            return "file", "reads a file"
        return None
    if kind in _WEB_LIBRARY:
        return "outside", "needs a web library to draw"
    if kind == "flograph.transform.row_sampling":
        if params.get("mode") == "random" and not params.get("seed"):
            return "random", "takes other rows at random each time"
        return None
    if kind in HANDS_ON:
        return None
    if kind not in RUNS:
        return "outside", "is a kind of step this check does not know"
    if kind == _CALLS_ITS_SETTING[0] and not any(
            params.get(p.name) in p.options for p in node.spec.params
            if p.name == _CALLS_ITS_SETTING[1]):
        return "outside", "has a setting that is none of its choices"
    if dated.did_go_by(kind, params):
        return "date", "goes by today's date"
    return None


#: Why one that reads files is left out if the file is an address.
WEB = "reads an address on the web"


def reads_again(node) -> bool:
    """Whether this step does nothing but read files, so that it may do so
    again. What it reads is for `files_of`, once its inputs are there."""
    return node.type_id in _READS_AGAIN and not node.forked


def _named(node, params: Mapping[str, Any],
           inputs: Mapping[str, Any]) -> list[str]:
    wired = [value for value in inputs.values() if value is not None]
    if node.type_id == "flograph.io.read_html":
        named = wired or [params.get("url")]
        if any(isinstance(text, str) and "<" in text and ">" in text
               for text in named):      # as the step tells it
            return []           # the page itself
    else:
        named = [params.get("path"), *wired]
    return [text for value in named if (text := str(value or "").strip())]


def on_the_web(node, params: Mapping[str, Any],
               inputs: Mapping[str, Any] = MappingProxyType({})) -> bool:
    """Whether what a step that `reads_again` reads is an address."""
    return any("://" in text for text in _named(node, params, inputs))


def files_of(node, params: Mapping[str, Any],
             inputs: Mapping[str, Any] = MappingProxyType({}),
             ) -> Optional[list[str]]:
    """The files and folders a step that `reads_again` reads, named in its
    settings or by what is wired to it. An empty list if there are none to
    read: a page itself is on the wire. None for any other step, and for one
    of these that reads a database or an address on the web."""
    if not reads_again(node) or on_the_web(node, params, inputs):
        return None
    named = _named(node, params, inputs)
    if (node.type_id == "flograph.io.read_file"
            and params.get("format") in (None, "auto", "sqlite")
            and (params.get("format") == "sqlite" or any(
                end.lower() in (".db", ".sqlite", ".sqlite3")
                for text in named for end in PurePath(text).suffixes))):
        return None
    return named


def hands_on(node) -> bool:
    """Whether this step's answer is its input: see `HANDS_ON`."""
    return node.type_id in HANDS_ON and not node.forked


def handed_on(node, params: Mapping[str, Any], value: Any) -> Any:
    """What a step in `HANDS_ON` gives for `value`."""
    if params.get("newline_at_end") and isinstance(value, str):
        return value.rstrip("\n") + "\n"
    return value


def adds(node, params: Mapping[str, Any]) -> bool:
    """Whether a step in `HANDS_ON` is set to put its rows behind those that
    are there already. Writing once more never puts such a file right: it
    has the rows twice then."""
    return hands_on(node) and "append" in (params.get("mode"),
                                           params.get("if_exists"))


def acts(node) -> bool:
    """Whether a run of this step can change something outside the flow. For
    a step that comes after it, what is read there may then be different."""
    if hands_on(node):
        return True
    reason = left_out(node, node.params)
    return reason is not None and (
        reason[0] in ("own-code", "flow")
        or node.type_id in _WRITES or node.type_id in _ASKS)


def writes_to(node, params: Mapping[str, Any]) -> str:
    """The file, or the table in a database, a step in its settings says it
    writes. "" when they don't."""
    names = [p.name for p in node.spec.params if p.type == "file_save"]
    if sources.writes_files(node.spec):
        names.append("destination")
    if hands_on(node):
        names += ["table", "path", "dataset_name"]
    return next((text for name in names
                 if (text := str(params.get(name) or "").strip())), "")
