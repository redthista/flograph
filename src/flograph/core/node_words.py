"""What people call the built-in steps, where the name alone doesn't say it.

Nobody who knows Excel looks for "Duplicate Row Filter": they type "remove
duplicates". `core.find_node` reads what is typed against these words as well
as against the names. A step's own name needn't be repeated here.

Five things to know before adding to it:

- **A word has to be true of the step.** Whoever picks "Goal Card" for "gauge"
  and gets a bar has lost more time than a search that finds nothing would have
  cost. Where a step does only half of what a word means, leave it out.
- The order of the steps decides between two that share a word: the one most
  people mean comes first. New ones go beside their kind.
- A phrase is found by all of its words in their order, and by nothing less:
  "append two tables" is not found by "append", so both are there.
- British spelling. "color" and "summarize" are read as "colour" and
  "summarise", "columns" as "column", and `drop_duplicates` as "drop
  duplicates", so one of each is enough. The word is shown beside the step it
  found, so write it the way it reads best.
- tests/test_find_node.py fails for a built-in step that has none.

It can't be a line in the step itself: the text of a script is part of what
its saved result is matched by, and one more line in it makes the step, and
all that is below it, run again in every project (as in `flograph.dated`).
"""
from __future__ import annotations


def _said(words: str) -> tuple[str, ...]:
    return tuple(word.strip() for word in words.split(","))


#: type id -> everyday words, separated by commas
WORDS: dict[str, tuple[str, ...]] = {
    "flograph.io.read_file": _said(
        "import, load data, load file, open file, input data, get data, "
        "data source, read data, from file, file reader"),
    "flograph.io.read_csv": _said(
        "import csv, open csv, load csv, csv reader, text file, txt, tsv, "
        "tab delimited, tab separated, delimited file, from text, "
        "comma separated"),
    "flograph.io.read_excel": _said(
        "import excel, open excel, load excel, excel reader, xlsx, xls, "
        "xlsm, ods, workbook, worksheet, spreadsheet, from workbook, sheet"),
    "flograph.connect.sql_query": _said(
        "database, sql, query, postgres, postgresql, mysql, mariadb, "
        "sql server, mssql, oracle, snowflake, bigquery, redshift, odbc, "
        "db reader, database reader, select, from database, connection, "
        "read_sql, write sql"),
    "flograph.connect.sql_write": _said(
        "insert into, insert, upsert, update table, save to database, "
        "database writer, to_sql, load to database, database, create table, "
        "append to table, write to database, db writer"),
    "flograph.transform.filter_rows": _said(
        "where, query, row filter, autofilter, keep rows, remove rows, "
        "delete rows, drop rows, find rows, exclude, condition, criteria, "
        "contains, starts with, greater than, having, isin, is null, regex, "
        "subset, row splitter, conditional split, anti join, semi join, "
        "last 12 months, last 30 days, recent rows, not in"),
    "flograph.transform.group_by": _said(
        "aggregate, summarise, sum, sumif, sumifs, total, subtotal, average, "
        "averageif, count, countif, countifs, mean, median, minimum, "
        "maximum, roll up, value counts, consolidate, agg, count rows, "
        "count records, number of rows, maxifs, minifs, add up, sum by, "
        "count by, collapse, how many of each, count distinct, "
        "distinct count, nunique, count unique, first per group, "
        "last per group, standard deviation, stdev"),
    "flograph.transform.join": _said(
        "merge, vlookup, xlookup, hlookup, lookup, look up, index match, "
        "joiner, left join, right join, inner join, outer join, full join, "
        "left outer join, right outer join, full outer join, "
        "merge queries, match two tables, combine tables, related, "
        "bring in columns, value lookup, rows that match"),
    "flograph.transform.select_columns": _said(
        "remove columns, drop columns, delete columns, keep columns, "
        "choose columns, hide columns, column filter, reorder columns, "
        "move columns, subset, column resorter, change column order"),
    "flograph.transform.sort": _said(
        "order by, sort_values, arrange, ascending, descending, a to z, "
        "largest to smallest, order rows, sorter, newest first, "
        "latest first, highest first, biggest first, smallest first"),
    "flograph.transform.conditional_column": _said(
        "if, if else, if then, ifs, if statement, case when, switch, "
        "rule engine, when otherwise, np.where, categorise, flag, nested if"),
    "flograph.transform.expression": _said(
        "formula, calculate, calculated column, custom column, add column, "
        "new column, compute, math formula, maths, eval, assign, mutate, "
        "derived column, multiply, divide, subtract, percentage, round, "
        "rounding, roundup, duplicate column, copy column, constant column, "
        "sumproduct, arrayformula, make a new column, work out, if, "
        "coalesce, isblank"),
    "flograph.transform.pivot": _said(
        "pivot table, pivot_table, long to wide, rows to columns, spread, "
        "dcast, reshape, count distinct, cross tab, nunique, distinct count, "
        "unstack"),
    "flograph.transform.unpivot": _said(
        "melt, wide to long, columns to rows, gather, stack columns, "
        "reshape, wide_to_long, unpivot other columns"),
    "flograph.transform.concatenate": _said(
        "append, append queries, append tables, append two tables, union, "
        "union all, stack, combine tables, "
        "add rows, rbind, bind rows, put tables under each other"),
    "flograph.transform.convert_types": _said(
        "change type, cast, data type, dtype, astype, text to number, "
        "number to text, text to date, to_datetime, to_numeric, parse dates, "
        "date format, convert to number, string to number, number to string, "
        "string to date, change data type, currency, amounts"),
    "flograph.transform.rename_columns": _said(
        "change column name, column names, alias, relabel, rename header"),
    "flograph.transform.duplicate_filter": _said(
        "remove duplicates, delete duplicates, drop duplicates, dedupe, "
        "deduplicate, distinct, "
        "unique, unique rows, find duplicates, repeated rows, duplicated, "
        "keep duplicates"),
    "flograph.transform.missing_values": _said(
        "blank, null, nan, empty, na, fillna, dropna, coalesce, "
        "remove blank rows, remove empty rows, remove nulls, replace null, "
        "fill blanks, missing data, impute, imputation, ifna"),
    "flograph.transform.window_function": _said(
        "running total, cumulative, cumsum, rank, ranking, moving average, "
        "rolling, rolling average, lag, lead, shift, previous row, next row, "
        "row_number, partition by, over, percent of total, "
        "percentage of total, share of total, "
        "multi-row formula, ntile, top n per group, dense_rank, "
        "year to date, table calculation"),
    "flograph.transform.fill": _said(
        "fill down, fill up, ffill, bfill, forward fill, backward fill, "
        "fill gaps, copy down, repeat value above"),
    "flograph.transform.split_column": _said(
        "text to columns, split text, separate, delimiter, str.split, "
        "split by comma, split into rows, split name, cell splitter, "
        "textsplit, flash fill, split function, split first and last name, "
        "first name"),
    "flograph.transform.merge_columns": _said(
        "combine columns, concat columns, concatenate text, join text, "
        "textjoin, full name, ampersand, join columns together, "
        "column combiner, merge cells"),
    "flograph.transform.replace_values": _said(
        "find and replace, substitute, map values, recode, change values, "
        "swap values, fix typo, standardise, mapping, regex replace, unify"),
    "flograph.transform.string_manipulation": _said(
        "uppercase, lowercase, upper, lower, proper, proper case, "
        "title case, trim, strip, replace text, change case, regex, "
        "find and replace, text functions, string replacer, string cleaner, "
        "capital letters, capitals"),
    "flograph.transform.text_extract": _said(
        "left, right, mid, first characters, last characters, substring, "
        "substr, before delimiter, after delimiter, between delimiters, len, "
        "length of text, extract text, flash fill, first letters, first word"),
    "flograph.transform.sanitise_columns": _said(
        "clean, clean text, clean data, data cleansing, trim, trim spaces, "
        "whitespace, tidy, extra spaces, non-breaking space, strip"),
    "flograph.transform.date_part": _said(
        "year, month, year from date, month from date, month name, quarter, "
        "week number, weeknum, weekday, "
        "day of week, day name, eomonth, end of month, start of month, "
        "financial year, fiscal year, age, age in years, extract date, hour, "
        "truncate date, extract date fields"),
    "flograph.transform.date_arithmetic": _said(
        "date difference, datediff, datedif, days between, how many days, "
        "networkdays, "
        "working days, business days, add days, dateadd, add months, edate, "
        "workday, subtract dates, duration, days overdue, "
        "date&time difference, due date"),
    "flograph.transform.period_comparison": _said(
        "year on year, year over year, yoy, month on month, "
        "month over month, mom, percentage change, percent change, "
        "pct_change, growth, variance, "
        "last year, prior year, same period last year, previous period, "
        "versus last month"),
    "flograph.transform.complete_date_range": _said(
        "missing dates, fill missing dates, date table, calendar table, "
        "date gaps, date series, every date, reindex"),
    "flograph.transform.index_column": _said(
        "row number, row_number, number the rows, row id, record id, "
        "add index, counter, "
        "sequence, reset_index, serial number, counter generation"),
    "flograph.transform.promote_headers": _said(
        "promote headers, use first row as headers, first row as header, "
        "header row, "
        "demote headers, skip rows, column headings"),
    "flograph.transform.row_sampling": _said(
        "sample, random sample, head, tail, limit, top n, top 10, top rows, "
        "first rows, last rows, bottom rows, keep top rows, first n rows, "
        "bottom n"),
    "flograph.transform.transpose": _said(
        "flip, rotate table, swap rows and columns, turn on its side"),
    "flograph.transform.explode_column": _said(
        "expand, expand to new rows, ungroup, unnest, flatten, list to rows, "
        "expand list"),
    "flograph.transform.crosstab": _said(
        "contingency table, two-way table, frequency table, "
        "cross tabulation, value counts, matrix, tabulate"),
    "flograph.transform.statistics": _said(
        "describe, summary, summary statistics, descriptive statistics, "
        "quartiles, standard deviation, std, stdev, percentiles, min max"),
    "flograph.transform.data_profile": _said(
        "column quality, column distribution, column profile, data overview, "
        "explore data, null count, countblank, unique count, info, "
        "field summary"),
    "flograph.transform.data_quality_gate": _said(
        "validate, validation, data validation, data check, check data, "
        "check for errors, rules, assert, test data, expectations, "
        "quality check, integrity, is the data ok, good data"),
    "flograph.transform.diff_tables": _said(
        "compare, compare two tables, what changed, reconcile, difference, "
        "changes, added and removed, find differences, spreadsheet compare, "
        "except, rows that don't match"),
    "flograph.transform.numeric_binning": _said(
        "bin, bins, buckets, bucket, bands, age bands, qcut, cut, quantile, "
        "decile, quartile, tile, ranges, group numbers, binner, "
        "histogram bins, group by age"),
    "flograph.transform.fuzzy_join": _said(
        "fuzzy match, fuzzy lookup, approximate match, similar names, "
        "nearly match, match names, misspelt names, levenshtein, "
        "record linkage, similarity"),
    "flograph.transform.asof_join": _said(
        "nearest date, closest time, merge_asof, latest before, time join, "
        "nearest match, price at date, rolling join"),
    "flograph.transform.lookup_chooser": _said(
        "vlookup, lookup file, reference table, choose lookup, rate table"),
    "flograph.transform.cohort_analysis": _said(
        "retention, churn, customer retention, signup month, cohort table"),
    "flograph.transform.pii_scan": _said(
        "personal data, gdpr, anonymise, redact, mask, sensitive data, "
        "privacy, credit card numbers, find emails, phone numbers"),
    "flograph.transform.apply_filters": _said(
        "filter another table, cross-filter, link slicers, use filters, "
        "apply slicer, sync filters"),
    "flograph.viz.show_table": _said(
        "view table, browse, preview, grid, data grid, matrix, "
        "conditional formatting, data bars, totals, grouped table, see data, "
        "look at data, drill down, totals row, red if negative"),
    "flograph.viz.show_plotly": _said(
        "chart, graph, plot, bar chart, column chart, line chart, "
        "line graph, pie chart, donut, doughnut, scatter plot, "
        "scatter chart, histogram, area chart, stacked bar, bubble chart, "
        "box plot, violin plot, treemap, sunburst, funnel, heatmap, "
        "heat map, 3d chart, timeline, combo chart, visualise, px, "
        "plotly express, trend, distribution, insert chart, charting, "
        "scatter, ggplot, dual axis, second axis, trendline"),
    "flograph.viz.card": _said(
        "kpi, big number, metric, measure, single value, headline number, "
        "number card, scorecard, total, distinct count, nunique, "
        "count distinct"),
    "flograph.viz.goal_card": _said(
        "kpi, target, progress bar, versus target, budget vs actual, goal, "
        "percent complete, quota, compared with last year"),
    "flograph.viz.slicer": _said(
        "filter card, tick list, interactive filter, dashboard filter, "
        "select values, drop down filter, hierarchy"),
    "flograph.viz.filter_page": _said(
        "filter all columns, filter panel, filters pane"),
    "flograph.viz.sparkline_card": _said(
        "trend, mini chart, small line chart, kpi"),
    "flograph.viz.status_light": _said(
        "traffic light, rag status, red amber green, indicator, alert, "
        "threshold, ok or not"),
    "flograph.viz.gantt": _said(
        "project plan, timeline, project schedule, tasks, roadmap, milestones"),
    "flograph.viz.table_style": _said(
        "conditional formatting, format table, colour cells, data bars, "
        "icon sets, highlight cells, cell colours, format rules, "
        "red if negative"),
    "flograph.viz.plotly_style": _said(
        "chart style, format chart, chart theme, chart colours, axis titles, "
        "legend, chart title, axis labels, gridlines"),
    "flograph.viz.chart_per_value_plotly": _said(
        "small multiples, facet, trellis, one chart per, repeat chart, "
        "multiple charts"),
    "flograph.viz.chart_per_value": _said(
        "small multiples, facet, trellis, one chart per, repeat chart, "
        "multiple charts, facetgrid"),
    "flograph.viz.show_plot": _said(
        "matplotlib, static chart, pyplot, simple chart"),
    "flograph.viz.calendar_heatmap": _said(
        "heatmap, heat map, activity calendar, contribution chart, "
        "year of days, calendar chart"),
    "flograph.viz.tile_map": _said(
        "map, regions, us states, uk map, choropleth, cartogram"),
    "flograph.viz.sankey_flow": _said(
        "flow diagram, alluvial, where it goes, money flow"),
    "flograph.viz.network_graph": _said(
        "network, nodes and edges, relationship diagram, graph theory, "
        "org chart"),
    "flograph.viz.circle_pack": _said(
        "bubble, bubbles, packed bubbles, bubble chart, hierarchy, "
        "nested circles"),
    "flograph.viz.bump_chart": _said(
        "rank over time, ranking chart, position over time"),
    "flograph.viz.slope_chart": _said(
        "before and after, two periods, change between, slope graph"),
    "flograph.viz.waffle": _said(
        "proportions, percent grid, parts of a whole, dot plot, pictogram"),
    "flograph.viz.alert_list": _said(
        "warnings, exceptions, needs attention, problems"),
    "flograph.viz.plain_english_summary": _said(
        "narrative, smart narrative, sentence, summary text, headline, "
        "commentary"),
    "flograph.viz.report_card": _said(
        "text block, markdown, write up, commentary, document"),
    "flograph.viz.plotly_table": _said(
        "table picture, table figure, styled table, printable table"),
    "flograph.viz.table_spec": _said(
        "columns and types, schema, structure, dtypes, info, data types, "
        "column list, metadata"),
    "flograph.viz.image": _said(
        "picture, photo, logo, png, jpg, jpeg, gif, svg, icon, screenshot, "
        "insert picture"),
    "flograph.viz.pdf_viewer": _said(
        "view pdf, show pdf, document, preview pdf"),
    "flograph.viz.mermaid": _said(
        "flowchart, flow chart, diagram, org chart, process map, "
        "sequence diagram, decision tree, state machine"),
    "flograph.viz.markdown_wiki": _said(
        "wiki, documentation, handbook, help pages, user guide, obsidian"),
    "flograph.viz.html_template": _said(
        "infographic, poster, custom card, scorecard, league table, "
        "cards per row"),
    "flograph.viz.svg_template": _said(
        "drawing, floor plan, custom graphic, draw your own gauge"),
    "flograph.viz.visual_style": _said(
        "theme, infographic style, fonts, look and feel, page style"),
    "flograph.viz.show_web": _said(
        "html, web page, browser, iframe, folium, altair, bokeh, embed, "
        "custom visual, javascript, website"),
    "flograph.viz.story": _said(
        "scrollytelling, narrative, storytelling, walk through"),
    "flograph.io.table": _said(
        "spreadsheet, type in data, manual entry, enter data, excel grid, "
        "create table, text input, table creator, cells, formula bar, "
        "freeze panes, vlookup, iferror, editable table, paste from excel, "
        "small table"),
    "flograph.io.write_excel": _said(
        "export to excel, save excel, save as excel, excel writer, xlsx, "
        "output data, write data, save data, to_excel, save, export, "
        "save workbook, output file"),
    "flograph.io.write_csv": _said(
        "export to csv, save as csv, csv writer, to_csv, output data, "
        "write data, save data, save, export, save file, output file, "
        "text file"),
    "flograph.io.write_excel_sheets": _said(
        "multiple sheets, several sheets, tabs, export to excel, workbook, "
        "worksheets, one file many sheets"),
    "flograph.io.save_report": _said(
        "pdf, export pdf, print to pdf, save as pdf, export report, "
        "html report"),
    "flograph.io.save_report_markdown": _said(
        "export markdown, md file, save markdown, report text"),
    "flograph.io.read_csv_folder": _said(
        "combine csv files, all files in folder, import folder, from folder, "
        "multiple files, combine files, wildcard, dynamic input, batch"),
    "flograph.io.read_excel_folder": _said(
        "combine excel files, combine workbooks, all files in folder, "
        "import folder, from folder, multiple files, multiple workbooks, "
        "combine files, dynamic input"),
    "flograph.io.read_csv_dict": _said(
        "separate tables from folder, dictionary, one table per file"),
    "flograph.io.read_json": _said(
        "import json, load json, json reader, jsonl, nested data, from json, "
        "json_normalize, flatten json"),
    "flograph.io.read_parquet": _said(
        "import parquet, load parquet, pq"),
    "flograph.io.read_parquet_folder": _said(
        "partitioned dataset, all files in folder, from folder"),
    "flograph.io.read_pdf": _said(
        "extract pdf, pdf text, invoice, import pdf, from pdf"),
    "flograph.io.read_pdf_folder": _said(
        "invoices, pdf text, statements, many pdfs, from folder"),
    "flograph.io.read_html": _said(
        "from web, web page, scrape, scrape website, web scraping, website, "
        "wikipedia, download table"),
    "flograph.io.read_sqlite": _said(
        "database, db file, sqlite reader, sql"),
    "flograph.io.read_managed_file": _said(
        "file inside project, embedded file, lookup file, stored file"),
    "flograph.io.managed_folder": _said(
        "embed files, attach files, upload files, files inside project, "
        "portable"),
    "flograph.io.upload_managed_file": _said(
        "attach file, embed file, store file"),
    "flograph.io.list_files": _said(
        "folder, directory, dir, file names, from folder, files in folder, "
        "glob, get file list, ls"),
    "flograph.io.watch_folder": _said(
        "new files, inbox, monitor folder, changed files, incremental, "
        "drop folder"),
    "flograph.io.write_json": _said(
        "export json, save json, to_json, json writer"),
    "flograph.io.write_parquet": _said(
        "export parquet, save parquet, to_parquet"),
    "flograph.io.write_sqlite": _said(
        "save to database, database, create database, to_sql"),
    "flograph.io.write_text": _said(
        "save text, save html, txt, log file, save file"),
    "flograph.io.write_icon": _said(
        "ico, favicon, make icon, windows icon"),
    "flograph.connect.duckdb_query": _said(
        "sql on tables, query tables, sqldf, in-memory sql, select, with, "
        "cte, sql, local sql, big files, write sql, query function"),
    "flograph.connect.http_request": _said(
        "api, rest api, get request, post, curl, download, url, web service, "
        "endpoint, json api, webhook, requests, from web"),
    "flograph.connect.rest_paginate": _said(
        "api, paged api, all pages, next page, rest api, cursor"),
    "flograph.connect.dataiku_source": _said(
        "dss, import dataset"),
    "flograph.connect.dataiku_upload": _said(
        "dss, push dataset, export to dataiku"),
    "flograph.connect.dataiku_action": _said(
        "dss, run scenario, build dataset, trigger job"),
    "flograph.input.choice": _said(
        "dropdown, drop down, drop down list, combo box, list box, picklist, "
        "radio button, options, select one, data validation, parameter, "
        "let the user choose"),
    "flograph.input.multi_choice": _said(
        "multi select, chips, choose several, pick many, tags, "
        "select multiple"),
    "flograph.input.checklist": _said(
        "checkboxes, tick list, pick many, multi select, select multiple"),
    "flograph.input.toggle": _said(
        "checkbox, check box, tick box, switch, on off, yes no, true false, "
        "boolean"),
    "flograph.input.slider": _said(
        "threshold, scroll bar, range slider, what if"),
    "flograph.input.between_slider": _said(
        "range, range slider, min and max, from to, two handles"),
    "flograph.input.number": _said(
        "number box, spin box, numeric input, enter number, integer, "
        "type a number"),
    "flograph.input.text": _said(
        "text box, input box, enter text, string, search box, type in"),
    "flograph.input.date": _said(
        "date picker, calendar, pick a date, today, as at date"),
    "flograph.input.date_range": _said(
        "from and to dates, start and end date, period, between dates, "
        "reporting period"),
    "flograph.input.date_time": _said(
        "timestamp, moment, datetime"),
    "flograph.input.time": _said(
        "time of day, clock, hour, time picker"),
    "flograph.input.colour": _said(
        "colour picker, swatch, hex colour, rgb"),
    "flograph.input.file_pick": _said(
        "choose file, browse for file, file picker, folder picker, upload, "
        "path, file chooser, upload a file"),
    "flograph.input.input_panel": _said(
        "filter pane, prompts, parameters, controls, settings page, "
        "cross-filter, dashboard filters, slicers"),
    "flograph.input.user_form": _said(
        "data entry form, form, enter record, submit, input form, new record"),
    "flograph.input.form_from_table": _said(
        "make a form, form fields, data entry form"),
    "flograph.util.variables": _said(
        "parameter, parameters, global, constants, settings, named value, "
        "config, env, manage parameters"),
    "flograph.util.constant": _said(
        "fixed value, single value, number, string, literal"),
    "flograph.util.note": _said(
        "comment, sticky note, text box, annotation, documentation, label, "
        "markdown, title, heading"),
    "flograph.util.action_button": _said(
        "button, refresh button, run button, macro button, trigger, "
        "go to page, message box, pop up, apply button, reset button"),
    "flograph.util.page_links": _said(
        "navigation, menu, tabs, go to page, page navigator, home button"),
    "flograph.util.as_of_stamp": _said(
        "last updated, last refreshed, timestamp, data as at, refresh time, "
        "now, freshness"),
    "flograph.util.goto": _said(
        "wireless, named link, link, teleport"),
    "flograph.util.goto_from": _said(
        "receive, wireless, goto, link"),
    "flograph.util.reroute": _said(
        "dot, tidy wires, bend, elbow, pass through, tidy canvas"),
    "flograph.scripting.python_script": _said(
        "python, code, custom code, script, pandas, function, lambda, vba, "
        "run a script"),
    "flograph.scripting.run_flow": _said(
        "sub flow, run another flow, call flow, metanode, child flow, "
        "run macro, nested flow"),
    "flograph.scripting.flow_output": _said(
        "return value, output of flow, workflow output, macro output"),
    "flograph.scripting.node_template": _said(
        "write a node, custom node, make a node, new node, example code"),
    "flograph.scripting.control_template": _said(
        "custom control, write a control, own slider, new input"),
    "flograph.scripting.webview_template": _said(
        "custom chart, javascript, d3, own visual, custom visual, js"),
    "flograph.automation.draft_emails": _said(
        "email, mail merge, outlook, emails to send, mailing, mail"),
    "flograph.automation.notify": _said(
        "message, slack, discord, ntfy, webhook, send email, email, alert, "
        "smtp, push notification, notification"),
    "flograph.automation.file_operations": _said(
        "copy file, move files, rename file, delete file, zip, archive, "
        "compress, move folder"),
    "flograph.automation.shell_command": _said(
        "command line, cmd, powershell, terminal, bash, batch file, "
        "run program, exe, subprocess, run command"),
    "flograph.automation.wait_for_file": _said(
        "sensor, until file exists, file trigger"),
    "flograph.ml.train_model": _said(
        "machine learning, regression, linear regression, predict, "
        "classification, random forest, decision tree, gradient boosting, "
        "fit, sklearn, logistic regression, supervised"),
    "flograph.ml.predict": _said(
        "score, scoring, apply model, inference, prediction, predictor"),
    "flograph.ml.train_test_split": _said(
        "partitioning, holdout, split rows, training set, test set, "
        "create samples"),
    "flograph.ml.cross_validation": _said(
        "k-fold, folds, validate model"),
    "flograph.ml.model_evaluation": _said(
        "accuracy, confusion matrix, score model, r squared, rmse, scorer, "
        "precision, recall"),
    "flograph.ml.kmeans_clustering": _said(
        "cluster, clustering, segment, segment customers, segmentation, "
        "groups of alike"),
    "flograph.ml.outlier_detection": _said(
        "outliers, anomaly, anomalies, z-score, iqr, unusual values, "
        "extreme values, clip"),
    "flograph.ml.correlation_matrix": _said(
        "correlation, correl, corr, relationship between columns, pearson, "
        "heatmap, which columns are related, related columns"),
    "flograph.ml.feature_scaler": _said(
        "normalise, normaliser, standardise, scale, min-max, z-score"),
    "flograph.ml.one_hot_encode": _said(
        "get_dummies, dummy variables, indicator columns"),
    "flograph.ml.label_encode": _said(
        "category to number, ordinal encoding, factorize, codes, "
        "category codes"),
    "flograph.ai.llm_enrich": _said(
        "ai, chatgpt, gpt, claude, prompt, summarise text, translate, "
        "write text, openai, generate text, ask ai, rewrite"),
    "flograph.ai.llm_classify": _said(
        "ai, categorise, sentiment, tag, label text, sort into categories, "
        "topic"),
    "flograph.ai.llm_extract": _said(
        "ai, pull out fields, extract from text, unstructured text, "
        "parse text, entity extraction, named entities"),
    "flograph.ai.llm_config": _said(
        "ai settings, api key, model settings, ai connection, openai, "
        "ollama, endpoint"),
}
