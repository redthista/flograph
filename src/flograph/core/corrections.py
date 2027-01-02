"""What an update put right, in words.

When a built-in step gives a different result than it used to, because it was
wrong before, an entry here says so in one sentence a spreadsheet user reads.
**Tools > What Changed** and `flograph check` show it above the figures that
moved.

The step's own version (`NODE["version"]`) is what makes its saved results
out of date and has the check run it again. So a correction made in shared
code under `core/` has to raise the version of every step it reaches as well,
or their saved results go on showing the old number as current;
tests/test_helper_reach.py fails until somebody has decided. Not every new
version is a correction: without an entry here the check says that the step
was updated, and what moved, if anything did.

Take the words from what was wrong, not from what was done about it, and from
a case that is a test. Newest last.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional


@dataclass(frozen=True)
class Correction:
    type_id: str
    #: the first version of the step that has it
    version: str
    #: the first flograph that has it, for a file that does not say which
    #: version of the step made its results (saved before 0.1.32)
    release: str
    says: str


CORRECTIONS: tuple[Correction, ...] = (
    Correction("flograph.io.table", "1.7", "0.1.32",
               "A Table fed by another Table lost its numbers with decimals."),
    Correction("flograph.io.table", "1.8", "0.1.32",
               "In a Date column, 03/04/2026 was handed on as 4 March "
               "while the grid showed 3 April, and a condition such as "
               ">£1,000 in COUNTIF or SUMIF was compared as text."),
    Correction("flograph.io.table", "1.8", "0.1.32",
               "Sorting or moving rows left a formula such as price times "
               "quantity reading the row it came from, so rows showed and "
               "sent on another row's total."),
    Correction("flograph.io.table", "1.8", "0.1.32",
               "In a table with an input, sorting, moving or deleting rows"
               " put what was typed beside them next to other rows at the "
               "next run, so check the columns you typed if you did that."),
    Correction("flograph.io.table", "1.8", "0.1.32",
               "In a table with an input, formulas that go by letters, "
               "such as C1 times D1, could read other columns once the "
               "input had a column more, fewer or renamed, or a column of "
               "your own was left blank, so check those formulas if that "
               "happened."),
    Correction("flograph.io.table", "1.8", "0.1.32",
               "COUNTIF, SUMIF and COUNTBLANK over a column that isn't in "
               "the table gave 0, where the Table now stops and names it."),
    Correction("flograph.io.table", "1.8", "0.1.32",
               "Whole numbers of 16 digits or more could change in their "
               "last digits, MAX and MIN over dates gave 0, and an input "
               "without rows went out as one blank row."),
    Correction("flograph.io.table", "1.8", "0.1.32",
               "A formula with a defined name in it, such as price times "
               "TaxRate, was filled down without moving, so every row went"
               " by the first row's amount, and rows that were filled that"
               " way have to be filled again."),
    Correction("flograph.io.table", "1.8", "0.1.32",
               "Moving a column left formulas on their old letters, so "
               "they read another column."),
    Correction("flograph.io.table", "1.8", "0.1.32",
               "Where the input had fewer rows for a while, as behind a "
               "filter, what you had typed beside the others was lost once"
               " the table was edited or unplugged, so check those columns"
               " if you did that."),
    Correction("flograph.io.read_csv", "1.1", "0.1.32",
               "In a file whose rows have one value more than the "
               "headings, as when every line ends with a comma, each value"
               " came in under the heading to its left, and in a large "
               "file one code could come in both as a number and as text."),
    Correction("flograph.io.read_csv", "1.1", "0.1.32",
               "Times such as 09:30 in Parse dates got the date of the day"
               " they were run, where they now get 1 January 2000."),
    Correction("flograph.io.read_csv_folder", "1.1", "0.1.32",
               "A code that was a number in one file and text in another "
               "became two codes, a heading with a stray space became a "
               "second, half-empty column, and dates could be read day "
               "first in one file and month first in the next."),
    Correction("flograph.io.read_csv_folder", "1.1", "0.1.32",
               "Times such as 09:30 in Parse dates got the date of the day"
               " they were run, where they now get 1 January 2000."),
    Correction("flograph.io.read_csv_dict", "1.1", "0.1.32",
               "In files whose rows have one value more than the headings,"
               " each value came in under the heading to its left, and "
               "dates such as 05/10/2026 were read month first."),
    Correction("flograph.io.read_csv_dict", "1.1", "0.1.32",
               "Times such as 09:30 in Parse dates got the date of the day"
               " they were run, where they now get 1 January 2000."),
    Correction("flograph.io.read_excel", "1.1", "0.1.32",
               "With Sheet set to *, a code that was a number on one sheet"
               " and text on another became two codes, and a heading with "
               "a stray space became a second, half-empty column."),
    Correction("flograph.io.read_excel", "1.1", "0.1.32",
               "Times such as 09:30 in Parse dates got the date of the day"
               " they were run, where they now get 1 January 2000."),
    Correction("flograph.io.read_excel_folder", "1.1", "0.1.32",
               "Headings that are dates were lost, so months from "
               "different workbooks could be added together, text far down"
               " a column of numbers came in blank, and Skip rows could "
               "take the title row for the headings."),
    Correction("flograph.io.read_excel_folder", "1.1", "0.1.32",
               "In Parse dates a year such as 2024 became a moment in "
               "1970, and times such as 09:30 got the date of the day they"
               " were run."),
    Correction("flograph.io.read_file", "1.1", "0.1.32",
               "Column types were ignored for JSON and Parquet files, and "
               "in a CSV file whose rows have one value more than the "
               "headings each value came in under the heading to its left."),
    Correction("flograph.io.read_file", "1.1", "0.1.32",
               "Times such as 09:30 in Parse dates got the date of the day"
               " they were run, where they now get 1 January 2000."),
    Correction("flograph.io.read_managed_file", "1.4", "0.1.32",
               "In a CSV file whose rows have one value more than the "
               "headings, each value came in under the heading to its "
               "left."),
    Correction("flograph.io.read_json", "1.1", "0.1.32",
               "A code such as 007 lost its zeros even where Column types "
               "said it was text, and a date such as 05/10/2026 was read "
               "as 10 May."),
    Correction("flograph.io.read_parquet", "1.1", "0.1.32",
               "With the fastparquet engine Row filters did nothing, so "
               "every row came in."),
    Correction("flograph.io.read_parquet_folder", "1.1", "0.1.32",
               "With the fastparquet engine Row filters did nothing, a "
               "column saved as a file's index disappeared, and a heading "
               "with a stray space became a second, half-empty column."),
    Correction("flograph.io.read_sqlite", "1.1", "0.1.32",
               "Parse dates turned a day written as 20261005 into 23 "
               "August 1970, and left dates it could not read blank "
               "without a word."),
    Correction("flograph.io.read_sqlite", "1.1", "0.1.32",
               "In Parse dates a year such as 2024 became a moment in "
               "1970, and times such as 09:30 got the date of the day they"
               " were run."),
    Correction("flograph.io.write_csv", "1.1", "0.1.32",
               "Adding rows to a file wrote the values in the order of the"
               " table's columns, so they stood under the wrong headings "
               "where the file had another order."),
    Correction("flograph.io.write_csv", "1.1", "0.1.32",
               "The first row added to a file that had no line end stood "
               "on its last line, and adding to a ZIP file made one that "
               "Read CSV can't read, where the step now stops."),
    Correction("flograph.io.write_csv", "1.1", "0.1.32",
               "Rows were also added to a file with quite other headings, "
               "where the step now stops and writes nothing."),
    Correction("flograph.io.write_csv", "1.1", "0.1.32",
               "Where several branches added rows to one file, those of a "
               "branch could be missing, mostly when the file wasn't there"
               " yet, so check files that were made that way."),
    Correction("flograph.io.write_csv", "1.1", "0.1.32",
               "With Write index on, row names were added under whatever "
               "heading stood there, so names of shops could stand under "
               "Customer."),
    Correction("flograph.io.write_excel", "1.1", "0.1.32",
               "Where several branches each added a sheet to one workbook,"
               " sheets went missing or the workbook could not be opened, "
               "so check workbooks that were made that way."),
    Correction("flograph.io.write_sqlite", "1.1", "0.1.32",
               "Where several branches wrote to one database at the same "
               "time, a run could stop because the table already existed."),
    Correction("flograph.io.write_json", "1.1", "0.1.32",
               "Where several branches wrote one file at the same time, it"
               " could hold a mix of both."),
    Correction("flograph.io.write_parquet", "1.1", "0.1.32",
               "Where several branches wrote one file at the same time, it"
               " could come out broken."),
    Correction("flograph.io.write_parquet", "1.2", "0.1.32",
               "With Partition by filled in, every run added its rows again, "
               "or hid those of earlier runs if fastparquet wrote them: the "
               "next run replaces the folders for the values in its table, so "
               "compare the total of any others with your source, and copy "
               "the folder first if you counted on rows being added, such as "
               "a few each day under one month."),
    Correction("flograph.io.write_excel_sheets", "1.1", "0.1.32",
               "Where several branches wrote one workbook at the same "
               "time, it could come out broken."),
    Correction("flograph.io.write_text", "1.1", "0.1.32",
               "Where several branches added to one file, the text of a "
               "branch could be missing, so check files that were made "
               "that way."),
    Correction("flograph.io.write_csv", "1.1", "0.1.32",
               "If the Encoding lacked a letter, the rows above it stayed "
               "in the file when the step stopped, and the next run added "
               "them again."),
    Correction("flograph.io.write_csv", "1.1", "0.1.32",
               "Rows added to a compressed file in utf-8-sig or utf-16 "
               "could get an invisible mark in front of their first value."),
    Correction("flograph.connect.sql_query", "1.1", "0.1.32",
               "Parse dates turned a day written as 20261005 into 23 "
               "August 1970, and left dates it could not read blank "
               "without a word."),
    Correction("flograph.connect.sql_query", "1.1", "0.1.32",
               "In Parse dates a year such as 2024 became a moment in "
               "1970, and times such as 09:30 got the date of the day they"
               " were run."),
    Correction("flograph.connect.dataiku_source", "1.2", "0.1.32",
               "In a downloaded file whose rows end with a comma each "
               "value came in under the heading to its left, long whole "
               "numbers beside a blank lost their last digits, and dates "
               "written day first could be read month first."),
    Correction("flograph.connect.http_request", "1.1", "0.1.32",
               "A query typed in the address itself was not sent, and a "
               "reply with a single record gave no row."),
    Correction("flograph.connect.rest_paginate", "1.1", "0.1.32",
               "It could leave out the first record, skip records where "
               "the service sent fewer than it was asked for, and stop at "
               "Max pages without saying that there were more; a query "
               "typed in the address itself was not sent."),
    Correction("flograph.scripting.run_flow", "1.3", "0.1.32",
               "When a step in the child flow left something out, this "
               "step showed the result without saying so."),
    Correction("flograph.scripting.control_template", "1.2", "0.1.32",
               "With a column of numbers held as text wired to Maximum, "
               "the limit went by the alphabet, so 95 counted as more than"
               " 320."),
    Correction("flograph.input.slider", "1.2", "0.1.32",
               "With a column of numbers held as text wired to Minimum or "
               "Maximum, the limit went by the alphabet, so 95 counted as "
               "more than 320."),
    Correction("flograph.input.number", "1.2", "0.1.32",
               "With a column of numbers held as text wired to Minimum or "
               "Maximum, the limit went by the alphabet, so 95 counted as "
               "more than 320."),
    Correction("flograph.input.between_slider", "1.2", "0.1.32",
               "With a column of numbers held as text wired to Minimum or "
               "Maximum, the limits went by the alphabet, so 95 counted as"
               " more than 320."),
    Correction("flograph.input.date", "1.2", "0.1.32",
               "A column of dates held as text and wired to Minimum or "
               "Maximum was ignored, so a day beyond the limit was handed "
               "on."),
    Correction("flograph.input.date_range", "1.1", "0.1.32",
               "A column of dates held as text and wired to Minimum or "
               "Maximum was ignored, so days beyond the limit were handed "
               "on."),
    Correction("flograph.input.choice", "1.2", "0.1.32",
               "A column of years with a blank in it listed the years, and"
               " handed on the one picked, with a point and a zero behind "
               "them."),
    Correction("flograph.input.multi_choice", "1.1", "0.1.32",
               "A column of years with a blank in it listed the years, and"
               " handed on the ticked ones, with a point and a zero behind"
               " them."),
    Correction("flograph.input.checklist", "1.1", "0.1.32",
               "A column of years with a blank in it listed the years, and"
               " handed on the ticked ones, with a point and a zero behind"
               " them."),
    Correction("flograph.input.input_panel", "1.2", "0.1.32",
               "A year picked in one table could miss the same year in "
               "another, and the last day of a range over dates held as "
               "text went by the alphabet."),
    Correction("flograph.input.input_panel", "1.2", "0.1.32",
               "A slider or number nobody had touched could already leave "
               "rows out when it was set to compare with less than or more"
               " than, and a range of dates kept no rows in a column of "
               "days such as 20260403."),
    Correction("flograph.transform.convert_types", "2.1", "0.1.32",
               "With a comma as the thousands mark, 280,00 became 28000; a"
               " column of plain numbers turned into dates came out in "
               "1970; and with Day comes first ticked, 2026-04-03 became 4"
               " March."),
    Correction("flograph.transform.convert_types", "2.1", "0.1.32",
               "A month such as Apr-26 turned into a date became 26 April "
               "of the year 1."),
    Correction("flograph.transform.convert_types", "2.1", "0.1.32",
               "Times such as 9:30 turned into dates got the date of the "
               "day they were run, where they now get 1 January 2000."),
    Correction("flograph.transform.group_by", "1.1", "0.1.32",
               "Amounts held as text were joined instead of added up and "
               "their largest went by the first digit, exact decimals were"
               " left out when no value columns were chosen, and the "
               "latest of dates held as text went by the day of the month."),
    Correction("flograph.transform.group_by", "1.1", "0.1.32",
               "The latest of dates held as text was a word such as TBC "
               "where one stood among them."),
    Correction("flograph.transform.group_by", "1.1", "0.1.32",
               "Where one was 24 hours or more, the longest of lengths of "
               "time such as 8:15 and 37:30 went by the alphabet."),
    Correction("flograph.transform.sort", "1.1", "0.1.32",
               "Numbers held as text were sorted by their first digit, as "
               "in 100, 20, 95, and dates held as text by the day of the "
               "month."),
    Correction("flograph.transform.sort", "1.1", "0.1.32",
               "Months held as text, such as Apr 2026 and Dec 2025, and "
               "times such as 9:30 and 10:15 were sorted by the alphabet."),
    Correction("flograph.transform.sort", "1.1", "0.1.32",
               "Where one was 24 hours or more, lengths of time such as "
               "8:15 and 37:30 went by the alphabet."),
    Correction("flograph.transform.join", "1.2", "0.1.32",
               "Rows with a blank key were matched with every other row "
               "with a blank key, so totals came out too high, and long "
               "whole numbers could lose their last digits where some rows"
               " had no match."),
    Correction("flograph.transform.asof_join", "1.1", "0.1.32",
               "Rows with a blank By value were matched with each other, "
               "and dates written day first could be read month first."),
    Correction("flograph.transform.fuzzy_join", "1.1", "0.1.32",
               "Names that were empty or only punctuation could be matched"
               " with each other."),
    Correction("flograph.transform.lookup_chooser", "1.3", "0.1.32",
               "Rows with a blank key were given the values from a blank "
               "line in the lookup, long whole numbers could lose their "
               "last digits when a row had no match, and a lookup file "
               "whose rows have one value more than its headings was read "
               "one column out."),
    Correction("flograph.transform.pivot", "1.4", "0.1.32",
               "With two or more row or column fields it added rows and "
               "columns for combinations that are not in the data, joined "
               "amounts held as text instead of adding them up, and took "
               "the largest of them, and the latest of dates held as text,"
               " by the alphabet."),
    Correction("flograph.transform.pivot", "1.4", "0.1.32",
               "The longest of lengths of time such as 8:15 and 37:30 went"
               " by the alphabet."),
    Correction("flograph.transform.crosstab", "1.1", "0.1.32",
               "The names of the rows were missing from the result, and "
               "amounts held as text were joined instead of added up."),
    Correction("flograph.transform.concatenate", "1.2", "0.1.32",
               "Headings that read the same, such as Amount with and "
               "without a space behind it, became two half-empty columns, "
               "so a total showed only part of the amounts."),
    Correction("flograph.transform.conditional_column", "1.3", "0.1.32",
               "Dates, times and amounts could be compared as plain text, "
               "so 9:30 counted as later than 10:00; blanks could pass a "
               "test; and the code 007 counted as 7."),
    Correction("flograph.transform.filter_rows", "1.3", "0.1.32",
               "Dates, amounts, times and percentages held as text could "
               "be compared by their first digits, so more than 50% left "
               "out 100%, and values that could not be compared were "
               "dropped without being counted."),
    Correction("flograph.transform.filter_rows", "1.3", "0.1.32",
               "A query that looked for one day in quotes found no rows in"
               " a column of dates, and with is one of, 1,000 was taken as"
               " two values, 1 and 0."),
    Correction("flograph.transform.filter_rows", "1.3", "0.1.32",
               "In a query, up to and including a date left out that day "
               "after midnight, and two columns of dates or times held as "
               "text were compared by the alphabet."),
    Correction("flograph.transform.filter_rows", "1.3", "0.1.32",
               "In a query on dates held as text, up to and including a "
               "day left out that day after midnight, where the step now "
               "stops and offers Convert Types."),
    Correction("flograph.transform.filter_rows", "1.4", "0.1.32",
               "In a query, a column of text beside and or or, as in "
               "amount above 1 and approved, let a row pass whatever it "
               "said, and a column of whole numbers went by odd and even, "
               "where the step now stops."),
    Correction("flograph.transform.filter_rows", "1.4", "0.1.32",
               "In a query, a blank among true and false could make an or "
               "fail though its other side was true, depending on which of "
               "the two came first."),
    Correction("flograph.transform.filter_rows", "1.4", "0.1.32",
               "In a query, two texts in quotes were never equal, so a flow "
               "variable compared with a text such as All let no row pass."),
    Correction("flograph.transform.filter_rows", "1.4", "0.1.32",
               "In a query, an amount with decimals, typed or in another "
               "column, was seldom found in a column of exact decimals, as a "
               "database gives it."),
    Correction("flograph.transform.filter_rows", "1.4", "0.1.32",
               "In a query, a second column given to a function that takes "
               "one, such as floor or sqrt, was overwritten with its answer, "
               "in the table that came in as well, where the step now stops."),
    Correction("flograph.transform.filter_rows", "1.4", "0.1.32",
               "In a query, a quote typed twice inside a text, as Excel has "
               "it for one quote, was left out, so the name O'Neil was not "
               "found."),
    Correction("flograph.transform.filter_rows", "1.4", "0.1.32",
               "In a query, a date in quotes beside today in quotes went by "
               "the alphabet, so a flow variable with a date in it counted as "
               "past even when it lay ahead."),
    Correction("flograph.transform.filter_rows", "1.4", "0.1.32",
               "In a query such as not paid or amount > 5, every row passed "
               "where paid is a column of 1 and 0."),
    Correction("flograph.transform.apply_filters", "1.2", "0.1.32",
               "A year ticked in one table could miss the same year in "
               "another, so rows that should have been kept were dropped."),
    Correction("flograph.transform.data_quality_gate", "1.1", "0.1.32",
               "Cells holding only spaces counted as filled, a check for "
               "repeats counted TRUE as a repeat of 1, and text beside a "
               "check for numbers failed or passed by how it was typed."),
    Correction("flograph.transform.window_function", "1.1", "0.1.32",
               "Rank and percent rank looked only at the first Order by "
               "column, rows with a blank in Partition by got no result, "
               "and with Order by on dates held as text running totals "
               "went by the day of the month."),
    Correction("flograph.transform.window_function", "1.1", "0.1.32",
               "With Order by, lengths of time such as 8:15 and 37:30 went"
               " by the alphabet."),
    Correction("flograph.transform.numeric_binning", "1.1", "0.1.32",
               "With Closed on the right turned off, a value equal to the "
               "very top edge got no bin."),
    Correction("flograph.transform.expression", "1.2", "0.1.32",
               "A date typed as '03/04/2026' was read month first whatever"
               " the PC's own order, looking for one day in a column of "
               "dates found nothing, and two columns of amounts held as "
               "text were compared by their first digits."),
    Correction("flograph.transform.expression", "1.2", "0.1.32",
               "Up to and including a date left out that day after "
               "midnight, and two columns of dates or times held as text "
               "were compared by the alphabet."),
    Correction("flograph.transform.expression", "1.2", "0.1.32",
               "With dates held as text, up to and including a day left "
               "out that day after midnight, where the step now stops and "
               "offers Convert Types."),
    Correction("flograph.transform.expression", "1.3", "0.1.32",
               "A column of text beside and or or, as in amount above 1 and "
               "approved, counted as true whatever it said, and a column of "
               "whole numbers went by odd and even, where the step now "
               "stops."),
    Correction("flograph.transform.expression", "1.3", "0.1.32",
               "A blank among true and false could make an or false though "
               "its other side was true, depending on which of the two came "
               "first, and not gave -2 and -1 for a column of 1 and 0."),
    Correction("flograph.transform.expression", "1.3", "0.1.32",
               "Two texts in quotes were never equal, so a flow variable "
               "compared with a text such as All gave false in every row."),
    Correction("flograph.transform.expression", "1.3", "0.1.32",
               "An amount with decimals, typed or in another column, seldom "
               "equalled the same one in a column of exact decimals, as a "
               "database gives it."),
    Correction("flograph.transform.expression", "1.3", "0.1.32",
               "Text cells with nothing in them could count as blank, but "
               "only in a column that holds no other text."),
    Correction("flograph.transform.expression", "1.3", "0.1.32",
               "An & between two columns gave false in every row where one of "
               "them had nothing in it, and now joins them as text."),
    Correction("flograph.transform.expression", "1.3", "0.1.32",
               "A second column given to a function that takes one, such as "
               "floor or sqrt, was overwritten with its answer, in the table "
               "that came in as well, where the step now stops."),
    Correction("flograph.transform.expression", "1.3", "0.1.32",
               "A method written with inplace, such as clip, changed its "
               "column in the table that came in as well, so that other steps "
               "could read the changed one."),
    Correction("flograph.transform.expression", "1.3", "0.1.32",
               "A quote typed twice inside a text, as Excel has it for one "
               "quote, was left out, so the name O'Neil was not found."),
    Correction("flograph.transform.expression", "1.3", "0.1.32",
               "A date in quotes beside today in quotes went by the alphabet, "
               "so a flow variable with a date in it counted as past even "
               "when it lay ahead."),
    Correction("flograph.transform.statistics", "1.1", "0.1.32",
               "Exact decimals, some date columns, and amounts and dates "
               "held as text were left out without a word."),
    Correction("flograph.transform.data_profile", "1.1", "0.1.32",
               "Columns of exact decimals had no mean, smallest or "
               "largest."),
    Correction("flograph.transform.diff_tables", "1.1", "0.1.32",
               "A change in the last digit of a long account number could "
               "be missed, while an empty text against a blank, or the "
               "same sum with a rounding difference, was shown as changed."),
    Correction("flograph.transform.date_part", "2.1", "0.1.32",
               "Dates held as text could be read with day and month "
               "swapped, and Day first even turned round dates written "
               "year first."),
    Correction("flograph.transform.date_part", "2.1", "0.1.32",
               "A month such as Apr-26 was read as 26 April of the year 1."),
    Correction("flograph.transform.date_arithmetic", "1.1", "0.1.32",
               "Dates held as text, and an End date typed into the "
               "settings, could be read with day and month swapped, which "
               "gave a wrong number of days."),
    Correction("flograph.transform.complete_date_range", "1.1", "0.1.32",
               "Dates held as text could be read with day and month "
               "swapped, and forward fill also filled cells that were "
               "blank in your own rows, not only in the rows it added."),
    Correction("flograph.transform.period_comparison", "1.1", "0.1.32",
               "Dates held as text could land in the wrong month because "
               "day and month were swapped, and rows with nothing in a "
               "Group by column got no comparison."),
    Correction("flograph.transform.cohort_analysis", "1.1", "0.1.32",
               "Dates held as text could put people into the wrong cohort "
               "because day and month were swapped, and a column of yours "
               "called cohort or period was overwritten."),
    Correction("flograph.transform.replace_values", "1.2", "0.1.32",
               "On a column of numbers only the first pair was used, so "
               "with 1 for Open and 2 for Closed the 2 stayed, and with "
               "Ignore case on blank cells were filled with the "
               "replacement."),
    Correction("flograph.transform.missing_values", "1.2", "0.1.32",
               "A 0 typed as Fill value was also put among dates, an empty"
               " Fill value put empty text among numbers, and a typed date"
               " such as 03/04/2026 was read month first."),
    Correction("flograph.transform.pii_scan", "1.1", "0.1.32",
               "Dates such as 2026-04-25 were taken for phone numbers, and"
               " in a table with repeated row numbers the findings named "
               "the wrong rows."),
    Correction("flograph.transform.split_column", "1.2", "0.1.32",
               "Whole numbers in a column with a blank were split with a "
               "decimal point and a zero behind them, and pieces cut off "
               "by Number of columns were not mentioned."),
    Correction("flograph.transform.unpivot", "1.1", "0.1.32",
               "A new column with the name of a retained one replaced its "
               "values."),
    Correction("flograph.transform.merge_columns", "1.1", "0.1.32",
               "A whole number was joined with a decimal point and a zero "
               "behind it when its column had a blank or a decimal "
               "somewhere."),
    Correction("flograph.transform.string_manipulation", "1.1", "0.1.32",
               "A whole number became text with a decimal point and a zero"
               " behind it when its column had a blank or a decimal "
               "somewhere."),
    Correction("flograph.transform.explode_column", "1.1", "0.1.32",
               "Whole numbers in a column with a blank were split with a "
               "decimal point and a zero behind them."),
    Correction("flograph.transform.promote_headers", "1.1", "0.1.32",
               "A year in the promoted row became a heading with a decimal"
               " point and a zero, and a date got a time of day behind it."),
    Correction("flograph.transform.rename_columns", "1.1", "0.1.32",
               "A new name that another column already had gave two "
               "columns of one name without a word."),
    Correction("flograph.ml.correlation_matrix", "1.1", "0.1.32",
               "Amounts held as text with commas or money signs counted as"
               " blank, so the correlation came from the other rows only, "
               "and exact decimals were left out when no columns were "
               "named."),
    Correction("flograph.ml.feature_scaler", "1.1", "0.1.32",
               "Columns of exact decimals, such as a database gives, were "
               "left unscaled without a word when no columns were named."),
    Correction("flograph.ml.kmeans_clustering", "1.1", "0.1.32",
               "Columns of exact decimals were left out of the grouping "
               "without a word when no columns were named."),
    Correction("flograph.ml.outlier_detection", "1.1", "0.1.32",
               "Columns of exact decimals were not checked, without a "
               "word, when no columns were named."),
    Correction("flograph.ml.train_model", "1.1", "0.1.32",
               "Exact decimals to predict were not treated as amounts, and"
               " feature columns of exact decimals were left out without a"
               " word when none were named."),
    Correction("flograph.ml.train_model", "1.1", "0.1.32",
               "With Task on auto, amounts held as text were learned as "
               "labels instead of numbers."),
    Correction("flograph.ml.cross_validation", "1.1", "0.1.32",
               "Exact decimals to predict were not treated as amounts, and"
               " feature columns of exact decimals were left out without a"
               " word when none were named."),
    Correction("flograph.ml.cross_validation", "1.1", "0.1.32",
               "With Task on auto, amounts held as text were learned as "
               "labels instead of numbers, and a category that no row has "
               "stopped the step."),
    Correction("flograph.ml.label_encode", "1.1", "0.1.32",
               "Values that the wired key does not know got the Missing as"
               " code without a word."),
    Correction("flograph.ml.one_hot_encode", "1.1", "0.1.32",
               "Values that the wired encoder does not know became all "
               "zeros without a word."),
    Correction("flograph.ml.model_evaluation", "1.1", "0.1.32",
               "Exact decimals, and numbers against numbers held as text, "
               "were compared as labels, which gave an accuracy of 0 "
               "instead of the size of the errors."),
    Correction("flograph.viz.card", "1.1", "0.1.32",
               "Amounts held as text were joined instead of added up, Min "
               "and Max went by the first digit, so 978 beat 19,910, dates"
               " held as text went by the day of the month, and a card "
               "without a value showed nan or None."),
    Correction("flograph.viz.card", "1.1", "0.1.32",
               "The latest of dates held as text was a word such as TBC "
               "where one stood among them."),
    Correction("flograph.viz.card", "1.1", "0.1.32",
               "Where one was 24 hours or more, the longest of lengths of "
               "time such as 8:15 and 37:30 went by the alphabet."),
    Correction("flograph.viz.show_table", "1.13", "0.1.32",
               "Sorting the table, by a rule or by its heading, read "
               "03/04/2026 month first whatever the flow said, and put "
               "amounts such as £1,200 in alphabetical order."),
    Correction("flograph.viz.show_table", "1.13", "0.1.32",
               "A total row over amounts held as text gave the largest by "
               "the alphabet or stayed blank without a word, and as a "
               "matrix the step joined such amounts and left out rows with"
               " an empty label."),
    Correction("flograph.viz.show_table", "1.13", "0.1.32",
               "Colour rules compared times, percentages and amounts held "
               "as text by the alphabet, so more than 50% missed 100%."),
    Correction("flograph.viz.table_style", "1.4", "0.1.32",
               "A rule for a code such as 007 was sent on as the number 7,"
               " so on a column of codes it could colour the wrong cells "
               "or none."),
    Correction("flograph.viz.alert_list", "1.2", "0.1.32",
               "An amount written 9,50 was shown as 950 in a message with "
               "a number format."),
    Correction("flograph.viz.status_light", "1.2", "0.1.32",
               "A value written with marks, such as £1,250 or 12%, gave a "
               "grey lamp, and nothing said why."),
    Correction("flograph.viz.plain_english_summary", "1.2", "0.1.32",
               "A value written with marks, such as £1,250 or 12%, was "
               "left out of the sentence, which could then say that "
               "nothing had changed."),
    Correction("flograph.viz.html_template", "1.1", "0.1.32",
               "Amounts written with a decimal comma were read up to a "
               "hundred times too large, amounts in brackets were left out"
               " of totals, and equal values got different ranks."),
    Correction("flograph.viz.story", "1.1", "0.1.32",
               "Amounts written with a decimal comma were read up to a "
               "hundred times too large, amounts in brackets were left out"
               " of totals, and equal values got different ranks."),
    Correction("flograph.viz.slicer", "1.6", "0.1.32",
               "A column of years with a blank in it listed the years with"
               " a decimal point and a zero, and a year ticked before the "
               "blank came in matched no rows."),
    Correction("flograph.viz.filter_page", "1.2", "0.1.32",
               "A date filter on dates written like 25/04/2026 was "
               "ignored, so every row passed, and a full stop, bracket or "
               "question mark in a contains box could let the wrong rows "
               "through."),
    Correction("flograph.viz.calendar_heatmap", "1.2", "0.1.32",
               "Dates held as text could colour the wrong day because day "
               "and month were swapped, and amounts such as £1,250 were "
               "left out of a day's total without a word."),
    Correction("flograph.viz.gantt", "1.1", "0.1.32",
               "Each start and finish was read by itself, so in one column"
               " 25/04/2026 was 25 April and 03/05/2026 was 5 March."),
    Correction("flograph.viz.gantt", "1.1", "0.1.32",
               "Times such as 9:30 without a date got the date of the day "
               "they were run, where they now get 1 January 2000."),
    Correction("flograph.viz.show_plotly", "2.6", "0.1.32",
               "Amounts held as text were drawn as equal steps instead of "
               "their real size, dates such as 25/04/2026 were put in "
               "alphabetical order, and clicking a year beside a blank, or"
               " a date with a time or a time zone, found no rows."),
    Correction("flograph.viz.show_plotly", "2.6", "0.1.32",
               "A zoom on a log axis passed on other rows than those in "
               "view, and a click on a horizontal bar found no rows."),
    Correction("flograph.viz.show_plotly", "2.6", "0.1.32",
               "After a zoom that ended in the hour the clocks change, or "
               "on dates held as text with both summer and winter offsets,"
               " the table output held every row instead of those in view."),
    Correction("flograph.viz.show_plotly", "2.6", "0.1.32",
               "Bars of two columns of numbers from a database could all "
               "come out 1 high, and a word such as TBC among dates "
               "written year first was missing from the chart."),
    Correction("flograph.viz.show_plotly", "2.6", "0.1.32",
               "Values from a compare table with real dates stood beside "
               "the bars instead of over them where the chart had its days"
               " as text, such as 20/04/2026."),
    Correction("flograph.viz.show_plotly", "2.6", "0.1.32",
               "Min and Max on a log axis were turned into powers of ten "
               "twice, so the chart showed a much shorter stretch than the"
               " one typed."),
    Correction("flograph.viz.show_plotly", "2.6", "0.1.32",
               "A chart split into facets was blank after a zoom along X, "
               "or with Min X and Max X typed."),
    Correction("flograph.viz.chart_per_value_plotly", "2.3", "0.1.32",
               "Amounts held as text were drawn as equal steps instead of "
               "their real size, dates such as 25/04/2026 were put in "
               "alphabetical order, and rows with nothing in Split by were"
               " left out without a word."),
    Correction("flograph.viz.chart_per_value_plotly", "2.3", "0.1.32",
               "A word such as TBC among dates written year first was "
               "missing from the chart."),
    Correction("flograph.viz.chart_per_value_plotly", "2.3", "0.1.32",
               "Values from a compare table with real dates stood beside "
               "the bars instead of over them where the chart had its days"
               " as text, such as 20/04/2026."),
    Correction("flograph.viz.chart_per_value_plotly", "2.3", "0.1.32",
               "With Log Y on, the axis ran over amounts that no chart "
               "has, so nothing could be read off it."),
    Correction("flograph.viz.show_plot", "1.1", "0.1.32",
               "Amounts held as text were drawn as equal steps instead of "
               "their real size, and dates held as text stood equally far "
               "apart whatever the time between them."),
    Correction("flograph.viz.chart_per_value", "1.1", "0.1.32",
               "Dates held as text stood equally far apart whatever the "
               "time between them, and rows with nothing in Split by were "
               "left out without a word."),
    Correction("flograph.viz.plotly_table", "1.1", "0.1.32",
               "Clicking a year or another whole number found no rows once"
               " its column had a blank."),
    Correction("flograph.viz.waffle", "1.1", "0.1.32",
               "Amounts such as £1,250 held as text were left out of the "
               "squares without a word, and categories below 0 made the "
               "percentages of the others wrong."),
    Correction("flograph.viz.tile_map", "1.1", "0.1.32",
               "Amounts such as £1,250 held as text were left out of a "
               "place's total without a word."),
    Correction("flograph.viz.bump_chart", "1.1", "0.1.32",
               "With two rows for one name in one period each row was "
               "ranked by itself instead of their sum, and amounts held as"
               " text with commas or money signs were left out."),
    Correction("flograph.viz.slope_chart", "1.1", "0.1.32",
               "With two rows for one name in one period only the last row"
               " counted instead of their sum, and amounts held as text "
               "with commas or money signs were left out."),
    Correction("flograph.viz.sankey_flow", "1.3", "0.1.32",
               "Amounts held as text with commas or money signs were left "
               "out of the flows, and rows with nothing in From or To were"
               " dropped without saying how many."),
    Correction("flograph.viz.circle_pack", "1.2", "0.1.32",
               "Amounts held as text with commas or money signs were left "
               "out of the circles, and rows with nothing to group by were"
               " dropped without a word."),
    Correction("flograph.viz.sparkline_card", "1.2", "0.1.32",
               "Amounts held as text with commas or money signs were left "
               "out of the total, and dates held as text such as "
               "25/04/2026 were not put in order by date."),
    Correction("flograph.viz.sparkline_card", "1.2", "0.1.32",
               "With Order by set, a row without a date counted as the "
               "latest one, so Last, the line and the change could show "
               "its value."),
    Correction("flograph.viz.sparkline_card", "1.2", "0.1.32",
               "With Order by, lengths of time such as 8:15 and 37:30 went"
               " by the alphabet."),
    Correction("flograph.transform.duplicate_filter", "1.1", "0.1.32",
               "A heading that is a number, such as 2025, or that has a "
               "space round it was not found, and the step stopped."),
    Correction("flograph.transform.text_extract", "1.1", "0.1.32",
               "In a column of whole numbers with a blank in it every "
               "number was read with a point and a zero behind it, so "
               "Length, First characters and Last characters counted those"
               " too."),
    Correction("flograph.transform.transpose", "1.1", "0.1.32",
               "New headings from a column of whole numbers with a blank "
               "in it had a point and a zero behind them, a blank there "
               "gave a column without a name, and whole numbers of 17 "
               "digits beside decimals lost their last digits."),
    Correction("flograph.transform.sanitise_columns", "1.2", "0.1.32",
               "A whole number that stood in a column of text could come "
               "out with a point and a zero behind it."),
    Correction("flograph.transform.fill", "1.1", "0.1.32",
               "Blank text in a column of categories was not filled, and a"
               " heading that is a number or has a space round it was not "
               "found."),
    Correction("flograph.transform.select_columns", "1.1", "0.1.32",
               "A column whose heading is a number, such as 2025, or has a"
               " space round it was not found."),
    Correction("flograph.ml.predict", "1.1", "0.1.32",
               "A feature whose heading is a number or has a space round "
               "it was not found, and the step stopped."),
    Correction("flograph.ml.train_test_split", "1.1", "0.1.32",
               "A column to stratify by whose heading is a number was not "
               "found, and an empty table stopped the step."),
    Correction("flograph.io.save_report", "1.1", "0.1.32",
               "A value in Save to with a point in it could save the report"
               " without its ending, and on Windows one with a colon, such "
               "as Beta: West, saved it where no program shows it, so look "
               "for reports that seem to be missing."),
    Correction("flograph.io.save_report", "1.1", "0.1.32",
               "The picture of a Show Plot had the shape of whichever card "
               "or tile had shown it last, and where a report gives the "
               "status of the flow it said that it was running."),
    Correction("flograph.io.save_report", "1.1", "0.1.32",
               "A report with columns side by side was not saved again when "
               "a chart or table in one of the columns changed, so the file "
               "kept the old one."),
    Correction("flograph.io.save_report_markdown", "1.1", "0.1.32",
               "A value in Save to with a point in it could save the text "
               "without its ending, and on Windows one with a colon, such "
               "as Beta: West, saved it where no program shows it."),
    Correction("flograph.scripting.run_flow", "1.4", "0.1.32",
               "A value that a control of the child flow doesn't take, such "
               "as 120 for a slider that ends at 100, was changed without a "
               "word, where the step now stops."),
    *(Correction(f"flograph.io.{step}", "1.2", "0.1.32",
                 "A whole number with more than 15 digits, such as an order "
                 "number, had other last digits in the Excel file, where it "
                 "is now text and in full, and text stays text unless the "
                 "step is set to write formulas.")
      for step in ("write_excel", "write_excel_sheets")),
    *(Correction(f"flograph.io.{step}", "1.2", "0.1.32",
                 "A moment just before midnight, such as the end of a month "
                 "from a database, was shown as the next day in the Excel "
                 "file, where it now keeps its day.")
      for step in ("write_excel", "write_excel_sheets")),
    *(Correction(f"flograph.transform.{step}", version, "0.1.32", says)
      for step, version in (("filter_rows", "1.4"), ("expression", "1.3"))
      for says in (
          "A variable in quotes whose value has a quote or a backslash in it, "
          "such as O'Brien, stopped the step or was compared as another text, "
          "where it is now taken as it is, so a quote or a backslash that was "
          "doubled, or a backslash that was put before a quote, has to come "
          "out of the value again.",
          'A value that was to end the quotes itself, such as North", "South, '
          "is one text now, so use a list for that.")),
    Correction("flograph.io.table", "1.9", "0.1.32",
               "What was typed beside a row of the input stood beside another "
               "one after the input got new rows, lost some or had another "
               "order, where it now goes with its row."),
    Correction("flograph.io.table", "1.9", "0.1.32",
               "After the input got more rows, a formula over all of them, "
               "such as a total for shares, or one filled down that reads the "
               "last one, went on reading those there were when it was typed, "
               "and one typed in the last row alone was copied into the new "
               "ones."),
    Correction("flograph.viz.show_plotly", "2.8", "0.1.32",
               "When a Plotly Style, layout or chart rule changed an axis "
               "to or from a log scale, Min and Max still used the old scale."),
    Correction("flograph.viz.chart_per_value_plotly", "2.5", "0.1.32",
               "When a Plotly Style, layout or chart rule changed an axis "
               "to or from a log scale, Min and Max still used the old scale."),
    Correction("flograph.io.read_excel", "1.2", "0.1.32",
               "A code held as text in the workbook, such as 007 or 1E5, "
               "came in as the number 7 or 100000."),
    Correction("flograph.io.read_file", "1.3", "0.1.32",
               "A code held as text in a workbook, such as 007 or 1E5, came "
               "in as the number 7 or 100000."),
    Correction("flograph.io.read_managed_file", "1.5", "0.1.32",
               "A code held as text in a workbook, such as 007 or 1E5, came "
               "in as the number 7 or 100000."),
    Correction("flograph.transform.lookup_chooser", "1.4", "0.1.32",
               "A code held as text in a workbook, such as 007 or 1E5, came "
               "in as the number 7 or 100000."),
    Correction("flograph.io.read_json", "1.2", "0.1.32",
               "Whole numbers such as 20260403, set to datetime64 under "
               "Column types, came in as moments in 1970."),
    Correction("flograph.io.read_sqlite", "1.2", "0.1.32",
               "Whole numbers such as 20260403, set to datetime64 under "
               "Column types, came in as moments in 1970."),
    Correction("flograph.io.write_csv", "1.2", "0.1.32",
               "With Write index on, rows added to a file could put their "
               "row numbers under a column of the file's own, such as a "
               "yes/no or a quantity, and are still in that file."),
    Correction("flograph.connect.sql_write", "1.1", "0.1.32",
               "With upsert, a row with nothing in a key column was added to "
               "the database again on every run, and is still there."),
    Correction("flograph.scripting.run_flow", "1.5", "0.1.32",
               "With a table wired in, customers called 1,000 and 1000, or a "
               "name with \"or\" in it, could get another one's lines, and "
               "a file made for everybody stood in each row's report column."),
    Correction("flograph.viz.show_plotly", "2.9", "0.1.33",
               "In a treemap, sunburst or icicle the parts filled only half"
               " of their group, and with three levels or more the groups "
               "were not the right size beside each other."),
    Correction("flograph.viz.chart_per_value_plotly", "2.6", "0.1.33",
               "In a treemap, sunburst or icicle the parts filled only half"
               " of their group, and with three levels or more the groups "
               "were not the right size beside each other."),
)


def number(version: Optional[str]) -> tuple[int, ...]:
    """A version as something to compare: "1.10" is above "1.9". Anything but
    text, in a file somebody edited by hand, is no version at all."""
    return tuple(int(part) for part in re.findall(
        r"\d+", version if isinstance(version, str) else ""))


def since(type_id: str, step: Optional[str], flograph: Optional[str],
          now: Optional[str] = None) -> list[Correction]:
    """What has been put right in this step since the edition that made a
    result: `step`, or, where that is not known, the one in `flograph`. Up to
    `now`, the edition of the step that is here, if that is given."""
    def is_new(entry: Correction) -> bool:
        if step:
            return number(step) < number(entry.version)
        return number(flograph) < number(entry.release)

    return [entry for entry in CORRECTIONS if entry.type_id == type_id
            and (now is None or number(entry.version) <= number(now))
            and is_new(entry)]
