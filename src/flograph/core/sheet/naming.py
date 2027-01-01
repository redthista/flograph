"""Which column names each row of a Table's input, such as the invoice number.

`choose` picks it when the first thing is typed beside a row. The choice is
stored with the sheet (``Sheet.known``) and shown with a key in the column's
heading, and from then on same_rows.py goes by that and nothing else. A column
can name the rows if it has a value in every row and none twice. `kinds_of`
says what each is good for, and `_in_turn` has the order: a code or the number
of something, then a name, then the number or date in front, then two or three
together, the furthest left first. A figure or a state never names a row. If
there is nothing else, none is chosen, and the rows go by place.
"""
from __future__ import annotations

import re
import unicodedata
from itertools import combinations
from typing import Iterable, Iterator, Optional

#: What a column can be good for: codes and the numbers of things; other text;
#: what only looks like such a number; another whole number where names stand;
#: a count from 1; dates, months and weeks. A figure and a state name nothing.
CODE, TEXT, NUMBER, WHOLE, COUNT, TIME, FIGURE, STATE = range(1, 9)

_WHOLE = re.compile(r"-?\d+")
#: 1,234.50 or (3%), but neither 1.1.2 nor 07700 900752
_AMOUNT = re.compile(
    r"[-+(]?[$€£]?\s?\d+(?:[.,' ]\d{3})*(?:[.,]\d+)?\s?[%$€£]?\)?")
_WITH_UNIT = re.compile(r"-?\d[\d.,']*\s[^\W\d_]{1,3}")          # 12 kg


def _set(words: str) -> frozenset:
    return frozenset(words.split())


_NUMBER = _set(
    "# no nr num number numbers nummer numer numero id uid uuid key code kod "
    "codigo codice ref reference referenz referencia riferimento sku ean gtin "
    "isbn barcode kennung matricule matricula cislo")
#: What has a number of its own, if that is all the heading says.
_THING = _set(
    "order invoice ticket case job claim po bestellung auftrag rechnung beleg "
    "vorgang commande facture factura pedido fattura ordine konto account")
_LINE = _set("line pos position row zeile ligne linea riga posten item")
_ONLY_NUMBER = _set("# no nr num number nummer numero")
#: What a figure is headed by, last of all, as in "Sales 2026 EUR". A place in
#: a ranking is another one each time.
_AMOUNT_OF = _set(
    "amount value revenue sales turnover income profit loss margin net gross "
    "total sum balance price cost costs spend spending budget actual forecast "
    "plan target rate rent fee salary wage wages pay tax vat qty quantity "
    "units pieces stock count hours visitors visits guests people population "
    "inhabitants headcount staff score points weight height width length area "
    "volume distance eur euro euros usd gbp chf huf jpy pln czk sek nok "
    "dkk betrag wert preis kosten umsatz menge anzahl summe saldo netto "
    "brutto gewinn bestand stunden besucher einwohner gehalt miete gewicht "
    "montant prix valeur solde quantite cout importe precio valor cantidad "
    "ventas coste importo prezzo valore ricavi quantita costo bedrag prijs "
    "omzet aantal rank rang place platz")
_MEASURED = _set(
    "per pro je par kg km years months weeks days jahre monate wochen tage")
_STATE = _set("status statut stage zustand")
_TIME = _set(
    "year month week weekday day hour time quarter date period yr wk jahr "
    "monat woche stunde quartal datum kw annee mois semaine jour heure "
    "trimestre periode ano mes semana dia hora anno mese settimana giorno ora "
    "jaar maand dag uur kwartaal")
_MONTHS = _set(
    "january february march april may june july august september october "
    "november december januar februar maerz marz mai juni juli oktober "
    "dezember janvier fevrier mars avril juin juillet aout septembre octobre "
    "novembre decembre enero febrero marzo abril mayo junio julio agosto "
    "septiembre octubre noviembre diciembre gennaio febbraio aprile maggio "
    "giugno luglio settembre ottobre dicembre janeiro fevereiro marco maio "
    "junho julho setembro outubro novembro dezembro januari februari maart "
    "mei augustus")
_DAYS = _set(
    "monday tuesday wednesday thursday friday saturday sunday montag dienstag "
    "mittwoch donnerstag freitag samstag sonntag lundi mardi mercredi jeudi "
    "vendredi samedi dimanche lunes martes miercoles jueves viernes sabado "
    "domingo")
_NAMED = _MONTHS | _DAYS | {word[:n] for word in _MONTHS for n in (3, 4)} | {
    word[:n] for word in _DAYS for n in (2, 3)}
_YEAR = r"(?:19|20)?\d\d"
#: Q3, 2026-H1, KW 12, Week 7/2026, 2026-08, 08/2026, a date, 12:30
_PERIOD = re.compile(
    rf"(?:{_YEAR}[-/. ]?)?(?:q[1-4]|h[12]|(?:kw|cw|w|wk|week|woche|semaine"
    r"|semana|quarter|quartal|month|monat|day|tag|year|jahr|fy)[ .\-]?"
    rf"\d{{1,4}})(?:[-/ ']{_YEAR})?"
    r"|(?:19|20)\d\d[-/.]\d{1,2}(?:[-/.]\d{1,2})?(?:[ t]\d.*)?"
    rf"|\d{{1,2}}[-/.]\d{{1,2}}[-/.]{_YEAR}|\d{{1,2}}[-/.](?:19|20)\d\d"
    r"|\d{1,2}:\d\d(?::\d\d)?")
#: 3 Aug 2026, Aug-26, Mon 03.08.
_WITH_NAME = re.compile(
    rf"(?:(?:{_YEAR}|\d{{1,2}})\.?[-/ ]?)?([a-z]{{3,}})\.?"
    rf"(?:[-/ .']{{0,2}}\d{{1,2}})?(?:[-/,. ']{{1,2}}{_YEAR})?")


def _plain(text: str) -> str:
    """In small letters without accents, so that März is marz."""
    text = unicodedata.normalize("NFKD", text.replace("°", "o"))
    return "".join(ch for ch in text
                   if not unicodedata.combining(ch)).casefold()


def _words(heading: str) -> list:
    apart = re.sub(r"(?<=[a-z])(?=[A-Z])|\([^)]*\)", " ", heading)
    return re.findall(r"[a-z]+|#", _plain(apart))


def _says_amount(words: list) -> bool:
    """Is it a heading like Revenue, Net Sales, Jahresumsatz, Rent per month
    or Hours this week?"""
    return bool(words) and (words[-1] in _AMOUNT_OF or re.fullmatch(
        r".+(betrag|wert|preis|kosten|umsatz|menge|anzahl|summe|bestand)",
        words[-1]) is not None or not (_TIME | _MEASURED).isdisjoint(words))


def _numbers_things(words: list) -> bool:
    """Is it a heading like Invoice No, Bestellnummer, SKU or Ticket?"""
    if len(words) == 1 and words[0] in _THING or _LINE.intersection(words):
        return True
    return any(
        (word in _NUMBER or re.fullmatch(r".+(nr|nummer|number|numer)", word))
        and words[k + 1:k + 2] != ["of"] for k, word in enumerate(words))


def says_time(heading: str) -> bool:
    """Is it a heading like Month, Fiscal Year or Week No, and says no more?"""
    words = {*_words(heading)}
    return bool(words & _TIME) and words <= _TIME | _ONLY_NUMBER | {
        "fiscal", "calendar", "financial"}


def _is_time(cell: str) -> bool:
    cell = _plain(cell).strip()
    if cell in _NAMED or _PERIOD.fullmatch(cell):
        return True
    match = _WITH_NAME.fullmatch(cell)
    return bool(match) and match[1] in _NAMED


def _kind_of(heading: str, col_type: str, cells: list) -> int:
    """What a column is good for by itself, or 0 if it is empty or has only
    yes and no."""
    filled = {*cells} - {""}
    if not filled or col_type == "bool":
        return 0
    if col_type == "date":
        return TIME
    if all(map(_WHOLE.fullmatch, filled)):
        return _kind_of_number(heading, filled, only_counts(cells))
    if all(map(_is_time, filled)):
        return TIME
    if col_type in ("number", "integer") or any(
            all(map(amount.fullmatch, filled))
            for amount in (_AMOUNT, _WITH_UNIT)):
        return FIGURE
    if not all(re.search(r"\d", cell) for cell in filled):
        return TEXT
    return CODE if _numbers_things(_words(heading)) or any(
        re.search(r"[^\W\d_]", cell) for cell in filled) else NUMBER


def _kind_of_number(heading: str, cells: set, counts: bool) -> int:
    words = _words(heading)
    if any(cell[0] == "0" and len(cell) > 1 for cell in cells):
        return CODE                                             # 0816
    if says_time(heading):
        return TIME
    if words and _ONLY_NUMBER.issuperset(words):
        return COUNT if counts else CODE
    if words and _LINE.issuperset(words) and counts:
        return FIGURE                           # whatever is there this time
    if _numbers_things(words):
        return CODE
    numbers = {*map(int, cells)}
    least, most = min(numbers), max(numbers)
    if least < 0 or _says_amount(words):
        return FIGURE
    if counts and len(numbers) > 3:             # 1, 2 or 1, 2, 3 by chance
        return COUNT
    # one after the other, as they are given out: 2041, 2043, 2044. Visitors
    # a day can be that as well.
    close = len(numbers) > 2 and least >= 100 and most - least <= (
        2 if len(numbers) < 5 else 5) * len(numbers)
    long = least >= 10 ** 7 and len({len(cell) for cell in cells}) == 1 \
        and any(number % 10 for number in numbers)      # and no round ones
    return NUMBER if close or long else WHOLE


def kinds_of(headings: list, types: list, columns: list) -> list:
    """What each of a table's columns is good for. For a whole number its
    place decides as well: 101 is a room in front of everything, or right
    behind the building. Further on it is a figure. And in front of
    everything "Status" isn't a state: these are the orders by status."""
    kinds = [STATE if c and not _STATE.isdisjoint(_words(heading))
             else _kind_of(heading, types[c], columns[c])
             for c, heading in enumerate(headings)]
    end = _front(kinds)
    for names in (CODE, TEXT), (NUMBER, WHOLE, COUNT):
        while end < len(kinds) and kinds[end] in names:
            end += 1
    return [FIGURE if kind == WHOLE and c >= end else kind
            for c, kind in enumerate(kinds)]


def _front(kinds: list) -> int:
    """The first column that is no count, figure or state."""
    return next((c for c, kind in enumerate(kinds)
                 if kind in (CODE, TEXT, NUMBER, WHOLE, TIME)), 0)


def only_counts(cells: Iterable) -> bool:
    """Does a column only number the rows, 1, 2, 3?"""
    cells = [*cells]
    return len(cells) > 1 and {*cells} in (
        {*map(str, range(len(cells)))}, {*map(str, range(1, len(cells) + 1))})


def _tell_apart(columns: list) -> bool:
    """Has each row other cells than the rows before it?"""
    seen: set = set()
    return not any(row in seen or seen.add(row) for row in zip(*columns))


def _in_turn(kinds: list, usable: list) -> Iterator[list]:
    """The columns that may name each row, the best first, and those of equal
    merit in one list."""
    def one(*which: int) -> list:
        return [(c,) for c in usable if kinds[c] in which]

    yield one(CODE)
    yield one(TEXT, NUMBER)
    # two names go before a count, but a count before what may be a figure
    # and before a date
    weak = () if one(COUNT) else (WHOLE, TIME)
    yield [each for each in one(WHOLE, *weak) if each[0] == _front(kinds)]
    parts = [c for (c,) in one(CODE, TEXT, NUMBER, *weak)][:12]
    for count in (2, 3):
        yield sorted(combinations(parts, count), key=lambda some: some[::-1])
    yield one(COUNT)
    yield one(TIME)


def _columns(headings: list, types: list, rows: list) -> tuple[list, list]:
    """The cells of each column, and what it is good for."""
    columns = [[*map(str.strip, cells)] for cells in zip(*rows)]
    return columns, kinds_of(headings, types, columns)


def choose(headings: list, types: list, rows: list,
           among: Optional[list] = None) -> list:
    """The places of the columns that name each of these rows, if need be only
    some `among` them, or none. If the text and the dates don't tell all rows
    apart, it is still those, without the columns that have gaps if there are
    others: rows that are the same there are taken in their order."""
    columns, kinds = _columns(headings, types, rows)
    several = [c for c in (range(len(kinds)) if among is None else among)
               if kinds[c] and (len({*columns[c]}) > 1 or len(rows) == 1
                                and kinds[c] != WHOLE)]
    usable = [c for c in several if all(columns[c])]
    for groups in _in_turn(kinds, usable):
        for group in groups:
            if _tell_apart([columns[c] for c in group]):
                return [*group]
    text = [c for c in several if kinds[c] in (CODE, TEXT, COUNT, TIME)]
    return [c for c in text if c in usable] or text


def staying(headings: list, types: list, was: list, now: list,
            among: Optional[list] = None) -> list:
    """The same for rows as they `was` and are `now`, if nobody chose while
    they were in sight: what names each row on both sides, and has at least
    half of its values still. Of equal merit, it is what stays for more. If
    all the machines are still there and some of their jobs are other ones,
    it is the machine."""
    before, kinds = _columns(headings, types, was)
    sides = before, _columns(headings, types, now)[0]
    usable = [c for c in (range(len(kinds)) if among is None else among)
              if kinds[c] and all(all(columns[c]) for columns in sides)]
    whole = [c for c in usable if kinds[c] <= NUMBER
             and sorted(before[c]) == sorted(sides[1][c])
             and _tell_apart([before[c]])]
    if whole:
        return [min(whole, key=lambda c: (kinds[c] > CODE, c))]

    def stay(group: tuple) -> int:
        cells = [[columns[c] for c in group] for columns in sides]
        return len({*zip(*cells[0])} & {*zip(*cells[1])}) \
            if all(map(_tell_apart, cells)) else 0

    for groups in filter(None, _in_turn(kinds, usable)):
        best = max(groups, key=stay)
        if 2 * stay(best) >= min(len(was), len(now)) > 0:
            return [*best]
    return []
