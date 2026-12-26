"""The functions of a formula, and the ways Excel writes one: Expression, and
the query of Filter Rows.

pandas works out the arithmetic, the comparisons and the methods, as it always
did (`conditions.evaluate`). What it has no word for is worked out here, on
whole columns and from the inside out: if, round, left and the like, and text
joined by & or +. Each answer becomes one more column beside the table's own,
so what `conditions` says of a column of dates or of numbers held as text goes
for it too. A formula with none of this in it is left alone: `read` says None.

A function's name is looked up in FUNCTIONS and nowhere else, so a formula
reaches nothing here that it couldn't before. No Qt, and pandas only inside
the functions.
"""
from __future__ import annotations

import ast
import keyword
import operator
import re
from functools import cached_property, reduce
from typing import NamedTuple

from .column_refs import as_typed, segments

#: pandas has these, written small. Excel's LOG is not among them: that is
#: log10, and pandas' log is the natural one.
PANDAS = ("abs", "sqrt", "exp", "sin", "cos", "tan", "floor", "ceil", "log10")
_RARELY_USED = ("log", "log1p", "expm1", "sinh", "cosh", "tanh", "arcsin",
                "arccos", "arctan", "arcsinh", "arccosh", "arctanh", "arctan2")

#: What somebody may look for under another name.
INSTEAD = {
    **dict.fromkeys(("log", "ln"), "log(a) is the natural logarithm, and "
                                   "log10(a) what Excel calls LOG"),
    **dict.fromkeys(("concat", "concatenate", "textjoin"),
                    'Write & between the texts: a & " " & b'),
    **dict.fromkeys(("where", "iif", "ifs"), 'Write if(a > b, "yes", "no")'),
    **dict.fromkeys(("isna", "isnull"), "Write isblank(a)"),
    **dict.fromkeys(("ifnull", "ifna", "nvl"), "Write coalesce(a, 0)"),
    **dict.fromkeys(("substring", "substr", "slice"),
                    "Write left(a, 3) or mid(a, 2, 3)"),
    **dict.fromkeys(("float", "value"),
                    "Convert Types turns text into numbers"),
    **dict.fromkeys(("str", "text"), 'Write a & "" for a number as text'),
    **dict.fromkeys(("average", "avg", "mean"),
                    "Write (a + b) / 2, or a.mean() for the whole column"),
    **dict.fromkeys(("sumif", "sumifs", "countif", "countifs", "averageif"),
                    "Group By works out one total for each group"),
    **dict.fromkeys(("vlookup", "xlookup", "hlookup", "lookup"),
                    "Join brings in the columns of another table"),
    **dict.fromkeys(("weekday", "weeknum", "quarter", "hour", "minute"),
                    "Date Part takes that out of a date"),
    **dict.fromkeys(("days", "datedif"),
                    "Write (b - a).dt.days for the whole days from a to b"),
    "sum": "Write a + b, or a.sum() for the whole column",
    "count": "Write a.count() for the whole column",
    "mod": "Write a % b", "power": "Write a ** b",
    "median": "Write a.median() for the whole column",
    "int": "Write floor(a)",
    # Towards 0 and away from it, below 0 too. 1.15 * 100 is held as a little
    # less than 115, which is what the round() in them is for.
    **dict.fromkeys(("rounddown", "trunc"), "Write this for 2 decimals: floor("
                    "round(abs(a) * 100, 6)) / 100 * if(a < 0, -1, 1)"),
    "roundup": "Write this for 2 decimals: ceil(round(abs(a) * 100, 6)) / 100 "
               "* if(a < 0, -1, 1)",
    "ceiling": "Write ceil(a), or ceil(a / 5) * 5 for steps of 5",
    "mround": "Write round(a / 5) * 5 for steps of 5",
    "contains": 'Write a.str.contains("x")',
    "substitute": 'Write a.str.replace("x", "y")',
    "today": "To compare a date with today, write 'today' in quotes",
    "now": "To compare a date with now, write 'now' in quotes",
}

#: Functions elsewhere that are not what they look like here: mode is no mod.
_NO_KIN = ("clean", "eomonth", "isin", "istext", "mode", "rand", "sign",
           "sort", "time", "xor")

#: Before the name of a function, where pandas would have one of its own.
_FN = "_fn_"
#: Stands beside the `and` that & becomes, and the `or` of a |, to tell them
#: from words that were typed.
JOIN = "_join_"
_WORDS = ("and", "or", "not", "in")
_TOKEN = re.compile(r"\s+|[^\W\d]\w*|\d+(?:\.\d*)?(?:[eE][+-]?\d+)?|\.\d+"
                    r"|==|!=|<=|>=|<>|\*\*|//|.", re.DOTALL)


class FormulaError(ValueError):
    """What is wrong with a formula. It never shows a cell of the data."""
    plain = True        # its message is for the user as it stands


class NoTest(FormulaError, TypeError):
    """An & that joins nothing, where pandas can't take it for a test as the
    columns are held now. Expression tries another way, as with any
    TypeError."""


# ------------------------------------------------------------------ reading

class Plan(NamedTuple):
    text: str               #: as it was typed
    tree: ast.expr
    fresh: bool             #: with a function or a spelling pandas hasn't got


def read(text: str, columns=()) -> "Plan | None":
    """The plan for a formula that has something for this module in it, or
    None: pandas then gets it untouched. `columns` are the names in it that
    are columns."""
    signs = {token for _kind, token, _gap in _tokens(text)}
    if "@" in signs:                    # pandas' own way to name something
        return None
    new, fresh = respell(text, columns)
    try:
        tree = ast.parse(new, mode="eval").body
    except (SyntaxError, ValueError):
        return None                     # pandas stops, and `reason` says why
    _note_brackets(tree, new)
    if fresh:
        tree = _InWords().visit(tree)
    if "^" in signs:
        _one_way(tree)
    if fresh or any(
            _is_logic(node) or isinstance(node, ast.BinOp)
            and isinstance(node.op, ast.Add)
            and (_is_text(node.left) or _is_text(node.right))
            for node in ast.walk(tree)):
        return Plan(text, tree, fresh)
    return None


def one_quote(text: str) -> str:
    """The formula with Excel's doubled quote in a text, 'O''Neil', as Python
    reads it. That glues the two halves together without the quote, and takes
    three of them at the start for a sign of its own."""
    out, last, empty, note = "", "", False, False
    for chunk, quoted in segments(text):
        note = note or not quoted and "#" in chunk
        touches = quoted and chunk[0] == last and not note
        if touches and empty:
            other = "'5\"'" if last == '"' else '"O\'Neil"'
            raise FormulaError(
                "Three quotes in a row can be read in two ways. Put the text "
                f"in the other kind of quotes, as in {other}")
        if touches:
            out += "'\"'" if last == '"' else '"\'"'
        out += chunk
        empty = not touches and len(chunk) == 2
        last = chunk[0] if quoted and chunk[0] != "`" else ""
    return out


def respell(text: str, columns=()) -> tuple:
    """(the formula as Python writes it, whether pandas could not have read
    it before). Text in quotes stays as it is, and so does a column that has
    the name of a function or of one of the words."""
    tokens = _tokens(text)
    out, fresh = [], False
    # The signs between the values in each open bracket. None in those of a
    # method, where a = names a setting: price.clip(upper=5).
    open_ = []
    for at, (kind, token, gap) in enumerate(tokens):
        last = tokens[at - 1] if at else ("", "", False)
        called = at + 1 < len(tokens) and tokens[at + 1][1] == "("
        new, low = token, token.lower()
        if kind == "name" and last[1] != ".":
            if called and low in FUNCTIONS and not (
                    low in _WORDS and _ends_a_value(last)):
                new = _FN + low
            elif called and low in PANDAS or low in _WORDS \
                    and token not in columns:
                new = low
            elif low in ("true", "false") and token not in columns \
                    and token in (low, token.upper()):
                new = token.capitalize()
        elif kind != "sign":
            pass
        elif token in "([":
            method = last[0] == "name" and at > 1 and tokens[at - 2][1] == "."
            open_.append(None if method and token == "(" else set())
        elif token in ")]":
            open_ = open_[:-1]
        elif token == "=":
            if not at:                  # =price * qty
                fresh = True
                continue
            if not open_ or open_[-1] is not None:
                new = "=="
        elif token in ",;" and open_ and open_[-1] is not None:
            new = ","
            open_[-1].add(token)
            if len(open_[-1]) > 1:
                raise FormulaError(
                    "There is a , and a ; between the values in one pair of "
                    "brackets. Write a number with a point, as in 1.5, and "
                    "the same sign between all the values")
        else:
            new = {"<>": "!=", "^": "**", "&": f" and {JOIN} and ",
                   "|": f" or {JOIN} or "}.get(token, token)
        fresh = fresh or new != token and token not in "&|"
        out.append(" " * gap + new)
    return "".join(out).strip(), fresh


def _tokens(text: str) -> list:
    """(what it is, the token, whether there is a space before it) for each
    piece of a formula, up to a # note."""
    out, gap = [], False
    for chunk, quoted in segments(text):
        for token in [chunk] if quoted else _TOKEN.findall(chunk):
            if token == "#":
                return out
            if token.isspace():
                gap = True
                continue
            kind = "text" if quoted else "name" if token.isidentifier() \
                else "number" if re.match(r"\.?\d", token) else "sign"
            out.append((kind, token, gap))
            gap = False
    return out


def _ends_a_value(token: tuple) -> bool:
    kind, text, _gap = token
    return kind in ("text", "number") or text in (")", "]") \
        or kind == "name" and text.lower() not in _WORDS


def _is_text(node) -> bool:
    return isinstance(node, ast.Constant) and isinstance(node.value, str)


def _is_logic(node) -> bool:
    """An and, or or not, or the & and | that stand as those in the tree."""
    return isinstance(node, ast.BoolOp) or isinstance(
        node, ast.UnaryOp) and isinstance(node.op, (ast.Not, ast.Invert))


def _is_test(node) -> bool:
    return isinstance(node, ast.Compare) or _is_logic(node)


class _InWords(ast.NodeTransformer):
    """and(a, b) as a and b, so that the two can't come to differ."""

    def visit_Call(self, node):
        self.generic_visit(node)
        name = getattr(node.func, "id", "")
        if name in (_FN + "and", _FN + "or") and node.args:
            return ast.BoolOp(ast.And() if name == _FN + "and" else ast.Or(),
                              node.args)
        return node


def _note_brackets(tree, text: str) -> None:
    """Marks each comparison, and each not, that has brackets of its own. A
    side of an & can only have a bracket before it and one behind it if they
    are its own."""
    line = text.encode()                # Python counts in bytes
    for node in ast.walk(tree):
        if isinstance(node, (ast.Compare, ast.UnaryOp)) \
                and node.end_lineno == 1:
            node.own = line[:node.col_offset].rstrip().endswith(b"(") \
                and line[node.end_col_offset:].lstrip().startswith(b")")


def _groups(node) -> list:
    """The sides of an and or an or, with those between & or | as one group.
    (a & b) & c is a & b & c, whether that joins or asks for all of them."""
    groups, tied = [], False
    for one in node.values:
        if isinstance(one, ast.Name) and one.id == JOIN:
            tied = True
            continue
        groups[-1].append(one) if tied else groups.append([one])
        tied = False
    for group in groups:
        if len(group) > 1 and isinstance(node.op, ast.And):
            group[:] = [side for one in group for side in _joined(one)]
    return groups


def _past_not(node):
    """What a not or a ~ without brackets of its own stands before."""
    while isinstance(node, ast.UnaryOp) and _is_logic(node) \
            and not getattr(node, "own", False):
        node = node.operand
    return node


def _joined(node) -> list:
    """The sides of a & b & c, or the one piece that anything else is."""
    if isinstance(node, ast.BoolOp) and isinstance(node.op, ast.And):
        first, *more = _groups(node)
        if not more:
            return first
    return [node]


def _no_test(sign: str, words: str, holds: str, like: str = "") -> str:
    """What to say where something else stands in place of a test."""
    needs = {"if()": "a test first", "not": "a test", "~": "a test"}.get(sign)
    like = like or ("a > b" if needs else "a = 1 and b = 4" if sign == "and"
                    else "a = 1 or a = 4")
    return (f"{sign} needs {needs or 'a test on each side'}, such as {like}, "
            f"and {words} {holds}")


def _one_way(tree) -> None:
    """-2^2 is 4 in Excel and -4 in Python, and 2^3^2 is 64 or 512."""
    for node in ast.walk(tree):
        inner = node.operand if isinstance(node, ast.UnaryOp) else \
            node.right if isinstance(node, ast.BinOp) and isinstance(
                node.op, ast.Pow) else None
        if isinstance(inner, ast.BinOp) and isinstance(inner.op, ast.Pow):
            raise FormulaError("This can be read in two ways. Put brackets "
                               "round what comes first, as in -(a^2) or "
                               "(-a)^2")


# -------------------------------------------------------------- working out

def _run_over(tree) -> set:
    """The columns that are multiplied or added up. 64 bits may be too few for
    what that makes of whole numbers, and pandas doesn't say so."""
    return {getattr(part, "id", "") for node in ast.walk(tree)
            if isinstance(node, ast.BinOp)
            and isinstance(node.op, (ast.Mult, ast.Pow))
            or isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and re.search(r"\W((cum)?(sum|prod)|r?(mul|pow))",
                          ast.unparse(node))
            for part in ast.walk(node)}


def work_out(plan: Plan, used, columns: dict, ctx, by_pandas):
    """The answer to a formula. `used` holds the columns it names, `columns`
    their headings, and `by_pandas(text, ctx)` is what pandas makes of a piece
    with nothing of ours in it. Answers are added to `used` and `columns`."""
    import pandas as pd

    work = _Work(plan.fresh, used, columns, ctx, by_pandas)
    # The columns that Expression may try again as whole numbers of 64 bits.
    whole = set(columns.values()).difference(map(
        columns.get, _run_over(plan.tree))) if plan.fresh else ()
    # pandas mixes Arrow's numbers with no others, such as the year of a date.
    for name, dtype in used.dtypes.items() if plan.fresh else ():
        if isinstance(dtype, pd.ArrowDtype) and dtype.kind in "iuf":
            used[name] = used[name].astype("Float64") if dtype.kind == "f" \
                else _whole(used[name])
    try:
        tree = work.visit(plan.tree)
        # With nothing worked out here pandas has it right: `a > b & ok`.
        answer = work.value(tree) if plan.fresh or work.done \
            else by_pandas(plan.text, ctx)
    except (TypeError, NotImplementedError) as why:
        if work.doubts:
            why = NoTest(work.doubts[0][1])
        why.whole = whole
        raise why from None
    for how, said in work.doubts if ctx is not None else ():
        getattr(ctx, how)(said)
    return answer


class _Work(ast.NodeTransformer):
    """Puts a column in place of each piece of a formula that is ours, what is
    inside first."""

    def __init__(self, fresh, used, columns, ctx, by_pandas) -> None:
        self.fresh = fresh
        self.used, self.columns, self.ctx = used, columns, ctx
        self.by_pandas = by_pandas
        self.done = False               # was anything worked out here?
        self.made: set = set()          # the columns that were
        #: What the piece at hand is: the "whole" formula, a "test", a "text",
        #: or any other "value" that something else works with.
        self.place = "whole"
        #: The columns that are texts put together with +, and those that are
        #: the answer to a test.
        self.joined: set = set()
        self.tests: set = set()
        self.looks: dict = {}           # what each column looked at is
        #: What to say of an & that joins nothing: ("lost" or "log", words).
        #: The formula stops with it if pandas can't take it for a test.
        self.doubts: list = []

    def words(self, node) -> str:
        """A piece of the formula, nearly as it was typed."""
        return re.sub(r"\b_column_\d+\b", lambda at: typed(
            self.columns.get(at[0], at[0])), ast.unparse(node))

    def value(self, node, ctx=None):
        """What a piece is, once everything of ours in it is worked out."""
        if isinstance(node, ast.Constant):
            return node.value
        if isinstance(node, ast.Name) and node.id in self.columns:
            return self.used[node.id]
        try:
            return self.by_pandas(ast.unparse(node), ctx or self.ctx)
        except TypeError as why:
            names = [one.id for one in ast.walk(node)
                     if isinstance(one, ast.Name) and one.id in self.columns]
            for name in names:      # (name + "x") * 2: name may be at fault
                if name in self.made and (made := self.given(
                        ast.Name(name), "")).sort not in ("numbers", "truth",
                                                          "blank"):
                    raise FormulaError(
                        f"{self.words(node)} needs numbers, and {made.words} "
                        f"{made.holds}") from None
            why.columns = [self.columns[name] for name in names
                           if name not in self.made]
            raise

    def given(self, node, by: str, ctx=None) -> "_Given":
        value, words = self.value(node, ctx), self.words(node)
        given = _Given(value, words, by, self.used.index,
                       self.heading(value, node, words))
        given.asks = isinstance(node, ast.Call) and bool(re.fullmatch(
            r"contains|startswith|endswith|(full)?match|is\w+",
            getattr(node.func, "attr", "")))
        return given

    def look(self, node, must=True) -> tuple:
        """(the piece, what it is). A column that pandas makes is kept in its
        place, so that it is made once. Without `must`, a piece of an old
        formula that can't be looked at by itself is left to pandas: None."""
        if getattr(node, "id", None) in self.looks:
            return node, self.looks[node.id]
        said = Held(self.ctx)
        try:
            given = self.given(node, "&", said)
        except Exception:
            if must or self.fresh:
                raise
            return node, None
        if given.column:
            if getattr(node, "id", None) not in self.columns:
                said.tell(self.ctx)
                node = self.keep(given.value, node, given.words)
            self.looks[node.id] = given
        return node, given

    def heading(self, cells, node, words: str):
        """What a message calls these cells: the column they are, or the
        first one they were made of."""
        from .conditions import _Made

        source = next((one.id for one in ast.walk(node) if isinstance(
            one, ast.Name) and one.id in self.columns), None)
        if source is None:
            return _Made(words, words, cells, False)
        if getattr(node, "id", None) == source:
            return self.columns[source]
        label = self.columns[source]
        if isinstance(label, _Made):
            return _Made(label.label, words, cells, label.dates)
        return _Made(label, words, cells, self.used[source].dtype.kind == "M")

    def keep(self, cells, node, words: str) -> ast.Name:
        """An answer as one more column, and the name that stands for it."""
        name = f"_column_{len(self.columns)}"
        self.columns[name] = self.heading(cells, node, words)
        self.used[name] = cells
        self.made.add(name)
        self.done = True
        return ast.Name(name)

    def inside(self, node, place: str, notes=None):
        """`visit` for a piece with this place in what stands round it. With
        the `notes` of an `and` round it, one in brackets is a part of that."""
        before, self.place = self.place, place
        node = self.visit(node) if notes is None or not _is_logic(node) \
            else self.branch(node, notes)
        self.place = before
        return node

    def generic_visit(self, node):
        before, self.place = self.place, "value"
        node = super().generic_visit(node)
        self.place = before
        return node

    def visit_Call(self, node):
        name = getattr(node.func, "id", "")
        if not name.startswith(_FN):
            return self.generic_visit(node)
        name = name[len(_FN):]
        first = "test" if name == "if" else "text" if name in _OF_TEXT \
            else "value"
        node.args = [self.inside(arg, "value" if at else first)
                     for at, arg in enumerate(node.args)]
        if wrong := wrong_count(name, node.args, self.words):
            raise FormulaError(wrong)
        given = [self.given(arg, f"{name}()") for arg in node.args]
        return self.keep(FUNCTIONS[name][3](given, self.used.index, self.ctx),
                         node, self.words(node).replace(_FN, "", 1))

    def visit_Compare(self, node):
        """With a function or a spelling of ours in the formula, a blank
        passes *not equal* and no other comparison, however its column is
        held. An old formula keeps the answer that pandas gives."""
        sides = [node.left, *node.comparators]
        chains = [at for at, side in enumerate(sides) if _is_logic(side)]
        wanted = "value"
        for at in set(range(len(sides))).difference(chains):
            sides[at] = self.inside(sides[at], "value")
            if chains and wanted == "value":    # (a & b) = code
                sides[at], text = self.is_text(sides[at])
                wanted = "text" if text else wanted
        for at in chains:
            sides[at] = self.inside(sides[at], wanted)
        node.left, *node.comparators = sides
        if not self.fresh:
            return node
        # In Excel an empty cell equals "". In a table it is no text, and
        # `region = ""` goes past it.
        if self.ctx is not None and any(
                _is_text(side) and not side.value for side in sides):
            for side in sides:
                name = getattr(side, "id", None)
                if name in self.columns and self.used[name].isna().any():
                    words = self.words(side)
                    self.ctx.log(f'{words} has blank cells, and none of them '
                                 f'is "". To find them, write '
                                 f'isblank({words})')
        given = self.given(node, "=")
        if not given.is_test:
            return node
        return self.answer(given.test().fillna(all(isinstance(
            op, (ast.NotEq, ast.NotIn)) for op in node.ops)), node)

    # ----------------------------------------------- and, or and not, & and |

    def visit_BoolOp(self, node):
        """and, or and not. A blank or true is true, a blank and false is
        false, and what is still open at the end didn't pass. pandas has that
        right for some types of column, and those are left to it."""
        notes: set = set()
        tree = self.branch(node, notes)
        if "open" not in notes or notes & {"left", "text"}:
            return tree
        tree = self.in_columns(tree)
        passed = self.passed(tree).fillna(False).astype(bool)
        return self.answer(passed if self.fresh else self.as_before(
            tree, passed), tree)

    def visit_UnaryOp(self, node):
        return self.visit_BoolOp(node) if _is_logic(node) \
            else self.generic_visit(node)

    def branch(self, node, notes: set):
        """An `and`, `or` or `not` with its sides worked out. `notes` gets
        "open" for a side that pandas may take the wrong way, "left" where an
        old formula goes on with one that is no test, and "text" where this is
        an & that joins."""
        if not isinstance(node, ast.BoolOp):
            sign = "~" if isinstance(node.op, ast.Invert) else "not"
            node.operand = self.side(self.inside(
                node.operand, "test", notes), sign, notes)
            return node
        both, groups, parts = isinstance(node.op, ast.And), _groups(node), []
        place = self.place if len(groups) == 1 else "test"
        for group in groups:
            tied, sign = len(group) > 1, "and" if both else "or"
            if tied and both:
                bare = any(isinstance(one, ast.Compare)
                           and not getattr(one, "own", False)
                           for one in map(_past_not, group))
                group = self.chain([self.inside(one, "value", notes)
                                    for one in group], place, notes, bare)
                if len(group) > 1:
                    sign = "&"
                elif len(groups) == 1:
                    notes.add("text")
                    return group[0]
            else:
                sign = "|" if tied else sign
                group = [self.inside(one, place if tied else "test", notes)
                         for one in group]
            parts += [self.side(one, sign, notes) for one in group]
        return parts[0] if len(parts) == 1 else ast.BoolOp(node.op, parts)

    def is_test(self, node) -> bool:
        return _is_test(node) or getattr(node, "id", None) in self.tests

    def is_text(self, node) -> tuple:
        """(the piece, whether it holds text), also of ("a", "b")."""
        if isinstance(node, (ast.Constant, ast.Tuple, ast.List)):
            return node, any(map(_is_text, getattr(node, "elts", [node])))
        node, given = self.look(node, must=False)
        return node, bool(given) and given.kind == "text"

    def side(self, node, sign: str, notes: set):
        """One side of an and, or or not, which has to be a test. pandas takes
        a text for true in every row, and a number by its bits."""
        import pandas as pd

        if self.is_test(node):
            return node
        node, given = self.look(node, must=False)
        dtype = given and getattr(given.value, "dtype", None)
        if given is None:
            notes.add("left")
        elif not given.is_test:
            self.doubt(given.no_test(sign), notes, self.fresh or sign in _WORDS)
        elif dtype != bool and (self.fresh or not isinstance(
                dtype, pd.BooleanDtype)):
            notes.add("open")
        return node

    def doubt(self, why: str, notes: set, stop: bool) -> None:
        """Something that is no test. Where & or | stands beside it, an old
        formula goes on as it always did, and says so."""
        if stop:
            raise FormulaError(why)
        if "left" not in notes:
            self.doubts.append(("lost", why))
        notes.add("left")

    def chain(self, group: list, place: str, notes: set, bare: bool) -> list:
        """The sides of a & b & c, or the one column of text that it makes. It
        joins with a text anywhere in it, and with a column that has nothing
        in it beside anything but a test. Two columns of numbers are a test to
        pandas, and that they stay. But beside a `bare` comparison, and where
        a text is wanted, no column of numbers is one, or `floor & unit = "1a"`
        would be wrong without a word while there are only the floors 0 and 1.
        `(price > 5) & flag` can mean one thing only, and an old formula knew
        no & that joins: a flag of 0 and 1 is a test in those."""
        if any(map(_is_text, group)):
            return [self.join(group)]
        looks = [(one, None) if self.is_test(one)
                 else self.look(one, must=False) for one in group]
        group = [one for one, _given in looks]
        if any(not given and not self.is_test(one) for one, given in looks):
            notes.add("left")
            return group
        given = [given for _one, given in looks if given]
        others = [one for one in given if not one.is_test]
        blank = any(one.sort == "blank" for one in given)
        tests = len(given) < len(group) or any(
            one.kind == "truth" for one in given)
        value = place in ("value", "text") and self.fresh
        if not tests and (blank and (others or value) or any(
                one.kind == "text" for one in given)):
            return [self.join(group)]
        odd = others
        if bare and self.fresh:         # `not floor & unit = "1a"`
            given += filter(None, (
                self.looks.get(getattr(_past_not(one), "id", None))
                for one in group if _is_logic(one)))
        if len(self.used) and (place == "text" or bare):
            odd = [one for one in given if one.kind != "truth" and (
                place == "text" or self.fresh or one.sort == "blank"
                or not one.is_test)]
        why = self.no_text(group, odd if tests else ())
        if others and not tests and place == "test":
            raise FormulaError(others[0].no_test("&"))
        if others:
            self.doubt(why, notes, value or tests and self.fresh)
        elif odd and self.fresh:
            raise FormulaError(why)
        elif odd or not tests and place != "test" and len(self.used):
            self.doubts.append(("lost" if odd or blank else "log", why))
        return group

    def no_text(self, group: list, others=()) -> str:
        """Why this & can't join its sides, and what to write. `others` are
        those that are no test, where one of them is."""
        words, test = [*map(self.words, group)], next(
            filter(self.is_test, group), None)
        whole = " & ".join(words)
        why = f"{whole} is read as a test and joins nothing" if not others \
            else (f"{whole} takes {others[0].words} for a test, and "
                  f"{others[0].words} {others[0].holds}")
        both = others and (f"write a test on each side, such as "
                           f"{others[0].as_test}")
        if test is None:
            return (f"{why}. To join them as text, write "
                    + ' & "" & '.join(words)
                    + (f". To ask for both, {both}" if both else ""))
        return (f'{why}. Put the joined text in brackets, as in (a & "x") = '
                f"b, or " + (both or f"make a text of the test: "
                                     f'if({self.words(test)}, "yes", "no")'))

    def join(self, group: list):
        """a & b as text. A blank adds nothing."""
        if any(map(self.is_test, group)):
            raise FormulaError(self.no_text(group))
        looks = [self.look(one) for one in group]
        whole = reduce(operator.add, (
            _text(one).fillna("") if one.column else _text(one)
            for _node, one in looks))
        if isinstance(whole, str):
            self.done = True
            return ast.Constant(whole)
        return self.keep(whole, ast.Tuple([node for node, _one in looks]),
                         "(" + " & ".join(one.words for _node, one in looks)
                         + ")")

    def in_columns(self, node):
        """These and, or and not, with every comparison among them worked out
        as a column."""
        if isinstance(node, ast.BoolOp):
            node.values = [self.in_columns(one) for one in node.values]
        elif _is_logic(node):
            node.operand = self.in_columns(node.operand)
        else:
            node = self.look(node)[0]
        return node

    def passed(self, node):
        """Which rows pass, and a blank where that is open."""
        if isinstance(node, ast.BoolOp):
            return reduce(operator.and_ if isinstance(node.op, ast.And)
                          else operator.or_, map(self.passed, node.values))
        if _is_logic(node):
            return ~self.passed(node.operand)
        return self.look(node)[1].test()

    def as_before(self, tree, passed):
        """The answer of pandas to an old formula, put right in the rows that
        it has wrong: 1 and 0 stay numbers, and one type keeps its blanks."""
        try:
            was = _Given(self.value(tree, Held()), "", "&", passed.index, "")
        except Exception:               # it can't mix these types
            return passed
        # -1 | 0 and 0 | 1 give a -1 and a 1 in one column, which is_test
        # takes for no flag.
        if not (was.column and (was.is_test or was.sort == "numbers"
                                and was.value.dropna().isin([-1, 0, 1]).all())):
            return passed
        wrong = was.test().fillna(False).astype(bool) != passed
        return was.value.mask(wrong, passed.astype(was.value.dtype))

    def answer(self, passed, node) -> ast.Name:
        """Which rows pass a test, in place of the test."""
        if self.fresh:
            passed = passed.astype(bool)
        kept = self.keep(passed, node, self.words(node))
        self.tests.add(kept.id)
        return kept

    def visit_BinOp(self, node):
        """name + "x" as text, blank where the name is. Two columns are left
        to pandas, which joins them the same way."""
        import pandas as pd

        from .conditions import _measure

        self.generic_visit(node)
        sides = node.left, node.right
        if not isinstance(node.op, ast.Add) or not any(
                _is_text(side) or getattr(side, "id", "") in self.joined
                for side in sides):
            return node
        one, two = given = [self.given(side, "+") for side in sides]
        for part, other in ((one, two), (two, one)):
            if part.sort not in ("text", "blank"):
                raise FormulaError(no_dates_sum(
                    self.words(node), part.words) if part.sort == "dates"
                    and _measure(str(other.value)) else
                    f"+ can't add {other.words} to {part.words}, which "
                    f"{part.holds}. To join them as text, write & in place "
                    f"of +")
        if not (one.column or two.column) and one.sort == two.sort:
            self.done = True
            return ast.Constant(one.value + two.value)
        whole = reduce(operator.add, (
            _texts(part) if part.sort == "blank" else _text(part)
            for part in given))
        for part in given:              # Arrow's own text stays that
            if part.kind == "text" and isinstance(getattr(
                    part.value, "dtype", None), pd.ArrowDtype):
                whole = whole.astype(part.value.dtype)
        kept = self.keep(whole, node, f"({self.words(node)})")
        self.joined.add(kept.id)
        return kept


def typed(heading) -> str:
    """A column as it stands in the formula, or what was typed for one that
    was made here."""
    return getattr(heading, "words", None) or as_typed(heading)


class Held:
    """In place of ctx, where a piece may be worked out once more: what it
    says, for later."""

    def __init__(self, ctx=None) -> None:
        self.lines: list = []
        # What `conditions` has said of a column, and says once.
        self._said_unread = set(getattr(ctx, "_said_unread", ()))

    def log(self, said) -> None:
        self.lines.append(("log", said))

    def lost(self, said) -> None:
        self.lines.append(("lost", said))

    def tell(self, ctx, but=()) -> None:
        if ctx is None:
            return
        for line in self.lines:
            if line not in but:
                getattr(ctx, line[0])(line[1])
        ctx._said_unread = self._said_unread | getattr(ctx, "_said_unread",
                                                       set())


_HOLDS = {"numbers": ("numbers", "a number"), "dates": ("dates", "a date"),
          "lengths": ("lengths of time", "a length of time"),
          "truth": ("true or false", "true or false"),
          "text": ("text", "text"), "blank": ("nothing", "blank")}


class _Given:
    """One value that a function gets: a column or a single one, what it
    holds, and how it was typed."""

    asks = False        # a method that asks something, as in name.str.isdigit()

    def __init__(self, value, words: str, by: str, index, label) -> None:
        import pandas as pd
        from pandas.api.types import is_list_like

        from .conditions import _is_true_or_false, _sort_of

        if is_list_like(value) and not isinstance(value, (
                pd.Series, pd.DataFrame)) and len(value) == len(index):
            value = pd.Series(value, index)     # price.values
        self.column = isinstance(value, pd.Series)
        if not self.column and is_list_like(value):
            raise FormulaError(f"{by} takes one value for each row, and "
                               f"{words} makes something else")
        self.sort = "blank"
        if self.column:
            if not value.index.equals(index):   # price.sort_values()
                value = value.reindex(index)
            if value.notna().any():
                self.sort, value = _sort_of(value)
            if isinstance(value.dtype, pd.CategoricalDtype):
                value = value.astype(value.dtype.categories.dtype)
        elif not pd.isna(value):
            self.sort = "truth" if _is_true_or_false(value) else "text" \
                if isinstance(value, str) else _sort_of(pd.Series([value]))[0]
        self.value, self.words, self.by, self.index = value, words, by, index
        self.label = label

    @property
    def holds(self) -> str:
        """For the end of a message: holds text, is a number."""
        return ("holds " if self.column else "is ") \
            + _HOLDS[self.sort][not self.column]

    @property
    def kind(self) -> str:
        """What it holds, or would if there were anything in it."""
        from pandas.api.types import is_bool_dtype, is_string_dtype

        dtype = getattr(self.value, "dtype", object)
        if self.sort == "blank" and self.asks:
            return "truth"
        if self.sort != "blank" or dtype == object:
            return self.sort
        return "text" if is_string_dtype(dtype) else \
            "truth" if is_bool_dtype(dtype) else "blank"

    @cached_property
    def is_test(self) -> bool:
        """Whether this can be passed or not: true or false, or a column with
        nothing but 0, 1 and blanks in it. Access and ODBC write -1 for 1."""
        if self.sort != "numbers":
            return self.sort in ("truth", "blank")
        if not self.column:                 # the 4 of `a = 1 or 4`
            return False
        cells = self.value.dropna()
        return any(bool(((cells == 0) | (cells == yes)).all())
                   for yes in (1, -1))

    def test(self):
        """Which rows pass, and a blank where that is open."""
        import pandas as pd

        if self.sort == "blank":
            return pd.Series(pd.NA, self.index, dtype="boolean")
        cells = self.cells()
        return cells.astype("boolean") if self.sort != "numbers" else (
            cells != 0).astype("boolean").mask(cells.isna())

    @property
    def as_test(self) -> str:
        """A test that this could stand in."""
        if self.sort == "numbers" and self.column \
                and (self.value.dropna() < 0).any():
            return f"{self.words} <> 0"     # -1 for yes, and others
        return self.words + {
            "text": ' = "Yes"', "blank": ' = "Yes"', "dates": ' > "2026-01-31"',
            "lengths": ' > "1 day"'}.get(self.sort, " > 0")

    def no_test(self, sign: str) -> str:
        """What to say where this stands as a test."""
        if not self.column:
            return _no_test(sign, self.words, self.holds)
        return _no_test(sign, self.words, self.holds, self.as_test) + (
            f". To ask whether it is filled in, write "
            f"not(isblank({self.words}))" if self.sort == "text" else "")

    def cells(self):
        """One for each row."""
        import pandas as pd

        return self.value if self.column else pd.Series(self.value, self.index)

    def numbers(self):
        """What to calculate with. Amounts held as text stop here as they do
        everywhere, with Convert Types to put them right."""
        from decimal import Decimal

        import numpy as np
        import pandas as pd

        from .amounts import amounts

        value = self.value
        if self.sort == "blank":
            return pd.Series(np.nan, self.index) if self.column else np.nan
        if self.sort == "text" and self.column:
            amounts(value, self.label, "worked out")    # stops
        if self.sort not in ("numbers", "truth"):
            raise FormulaError(f"{self.by} needs numbers, and {self.words} "
                               f"{self.holds}")
        if not self.column:
            return float(value) if isinstance(value, Decimal) else value * 1
        if self.sort == "truth":
            return value.astype("boolean").astype("Int64")
        if value.dtype.kind in "if":
            return value
        cells = value.astype(object)
        filled = cells.dropna()
        kind = pd.api.types.infer_dtype(filled)
        if kind in ("decimal", "mixed", "mixed-integer") and (
                filled.abs() > 2 ** 53).any() and all(
                abs(cell) < 10 ** 300 and cell == int(cell)
                for cell in filled):
            # The ids of a database, which lose their last digit as floats,
            # also with whole numbers among them, as coalesce() makes them.
            cells = pd.Series([None if gap else int(cell) for cell, gap
                               in zip(cells, cells.isna())], cells.index,
                              dtype=object)
        elif kind != "integer":
            return pd.to_numeric(cells).astype("float64")
        try:                                # a long one keeps its last digit
            return cells.astype("Int64")
        except OverflowError:
            raise FormulaError(
                f"{self.by} can't work with whole numbers of 19 digits or "
                f"more, and {self.words} has some. {self.words} & \"\" makes "
                f"text of them") from None


def _text(given: _Given):
    """A value as text, a whole number as 5 and not 5.0. A blank stays one."""
    import pandas as pd

    from .amounts import whole_text
    from .conditions import shown, shown_text

    if not given.column:
        return "" if given.sort == "blank" else shown(_short(given.value))
    if given.sort in ("dates", "lengths", "truth"):
        return shown_text(given.value).astype("str")
    if isinstance(given.value.dtype, pd.StringDtype):
        return given.value.astype("str")
    cells = given.value
    if given.sort == "numbers" and cells.dtype.kind == "O":
        # Not with map(), which makes decimals of whole numbers with a gap.
        cells = pd.Series([_short(cell) for cell in cells], cells.index,
                          dtype=object)
    elif given.sort == "numbers" and cells.dtype.kind == "f" \
            and getattr(cells.dtype, "itemsize", 8) == 8:
        cells = cells.map(_short, na_action="ignore")
    return whole_text(cells).astype("str")


def _short(value):
    """A decimal by the 15 digits that Excel shows: 0.1 + 0.2 is held as
    0.30000000000000004. A whole number keeps all of its digits."""
    return float(f"{value:.15g}") if isinstance(value, float) \
        and abs(value) < 1e15 and not value.is_integer() else value


def _texts(given: _Given):
    """The same with one for each row."""
    import pandas as pd

    text = _text(given)
    return text if given.column else pd.Series(
        text if given.sort != "blank" else None, given.index, dtype="str")


# ------------------------------------------------------------ the functions

def _if(given, index, ctx):
    test, then, *other = given
    if not test.is_test:
        raise FormulaError(test.no_test("if()"))
    # Where a blank leaves it open, the row didn't pass, as in Filter Rows.
    hit = test.test().fillna(False).to_numpy(dtype=bool)
    return _choose(hit, then, other[0] if other else None, index, ctx)


def _choose(hit, then, other, index, ctx):
    """`then` in the rows of `hit` and `other` in the rest. A column of two
    kinds keeps both, and the log says so."""
    import pandas as pd

    ways = [way for way in (then, other) if way and way.sort != "blank"]
    if not ways:                                    # a blank of its own kind
        return next((way.value for way in (then, other)
                     if way and way.column), pd.Series(float("nan"), index))
    if len(ways) == 1:
        rows = hit if ways[0] is then else ~hit
        cells = ways[0].cells()
        return cells if rows.all() else _with_room(cells).where(rows)
    one, two = then.cells(), other.cells()
    zoned = [getattr(each.dtype, "tz", None) is not None
             for each in (one, two)]
    if then.sort == other.sort and zoned[0] == zoned[1]:
        held = _alike(one, two)
        if then.sort == "numbers" and one.dtype != two.dtype \
                and one.dtype.kind != "f" \
                and "O" in (one.dtype.kind, two.dtype.kind):
            # pandas would make a float of a whole number or an exact decimal.
            # It can't compare objects with an NA among them.
            held = [each.astype(object).where(each.notna())
                    for each in held]
        out = held[0].where(hit, held[1])
        _say_rounded(out, ((then.words, one[hit]), (other.words, two[~hit])),
                     ctx)
        return out
    if hit.all() or not hit.any():                  # only one of them is used
        return one if hit.all() else two
    if ctx is not None:
        empty = any(not way.column and way.value == "" for way in ways)
        kinds = [_HOLDS[way.sort][0] for way in ways]
        if then.sort == other.sort:
            kinds = [f"dates with{'' if zone else 'out'} a time zone"
                     for zone in zoned]
        ctx.log(f"{then.by} gives {kinds[0]} in some rows and {kinds[1]} in "
                f"others ({then.words}, {other.words}), so the column holds "
                f"both." + (
                    ' Write None in place of "" to leave those cells blank.'
                    if empty else ""))
    return one.astype(object).where(hit, two.astype(object))


def _with_room(cells):
    """Cells that can take a blank: a whole number of 17 digits keeps the last
    one, and true stays true."""
    from .pairing import whole_safe

    if cells.dtype == bool:
        return cells.astype("boolean")
    return whole_safe(cells.to_frame("")).iloc[:, 0]


def _alike(one, two):
    """Two columns of a kind, held in one way: 3.5 has no place among whole
    numbers that may be blank. Those stay whole beside decimals that are."""
    import numpy as np
    import pandas as pd

    kinds = {one.dtype.kind, two.dtype.kind}
    if one.dtype == two.dtype or not kinds <= set("iufb") \
            or "f" not in kinds and all(isinstance(each.dtype, np.dtype)
                                        for each in (one, two)):
        return one, two
    if "f" not in kinds:
        longer = "u" in kinds and any((each >= 2 ** 63).any()
                                      for each in (one, two))
        return [each.astype("boolean" if "b" in kinds else
                            object if longer else "Int64")
                for each in (one, two)]
    if len(kinds) > 1 and all(
            ((filled % 1 == 0) & (filled.abs() < 2.0 ** 63)).all()
            for filled in (one.dropna(), two.dropna())):
        return [each.astype("Int64") for each in (one, two)]
    return [pd.Series(each.to_numpy("float64", na_value=np.nan), each.index)
            for each in (one, two)]


def _whole(cells):
    """Arrow's whole numbers as pandas' own. pandas itself goes by way of
    floats where there is a blank, which lose the last of 17 digits."""
    import pandas as pd

    filled = cells.fillna(0).to_numpy()
    if (filled >= 2 ** 63).any():
        return cells
    return pd.Series(pd.arrays.IntegerArray(
        filled.astype("int64"), cells.isna().to_numpy(dtype=bool).copy()),
        cells.index)


def _say_rounded(out, used, ctx) -> None:
    """A decimal can't hold every whole number of 17 digits. `used` has what
    was typed for some columns, and their cells that are in `out`."""
    for words, cells in used if ctx is not None and out.dtype.kind == "f" \
            else ():
        if cells.dtype.kind in "iu":
            cells = cells[(cells.abs() > 2 ** 53).fillna(False)]
        long = [cell for cell in cells.dropna() if _is_rounded(cell)] \
            if cells.dtype.kind in "iuO" else ()
        if len(long):
            ctx.lost(f'{len(long):,} of the whole numbers in {words} '
                     f'{"is" if len(long) == 1 else "are"} too long for a '
                     f'column that holds decimals, and lost the last digits. '
                     f'{words} & "" keeps them as text, such as \'{long[0]}\'')


def _is_rounded(cell) -> bool:
    """Whether this is a whole number that a decimal can't hold."""
    return not isinstance(cell, float) and 2 ** 53 < abs(cell) < 10 ** 300 \
        and cell % 1 == 0 and int(float(cell)) != int(cell)


def _coalesce(given, index, ctx):
    from .conditions import blank

    out, *rest = given
    for one in rest:
        if out.sort == "blank" or not out.column and not str(
                out.value).strip():         # "", as an empty ${variable} is
            out = one
        elif out.column:
            filled = ~blank(out.value).to_numpy(dtype=bool)
            out = _Given(_choose(filled, out, one, index, ctx), out.words,
                         out.by, index, out.label)
    return out.cells()


def _round(given, index, ctx):
    import numpy as np
    import pandas as pd

    digits = given[1].numbers() if len(given) > 1 else 0
    if len(given) > 1 and given[1].column or digits != digits // 1:
        raise FormulaError("round() takes one whole number of decimals for "
                           "all rows, as in round(price, 2)")
    digits = max(-300, min(300, int(digits)))
    cells = _row_by_row(given[0].numbers(), index)
    if cells.dtype.kind in "iu" and digits >= 0:
        return cells
    # By its digits, for a long one. Beyond these 64 bits would run over.
    if cells.dtype.kind in "iu" and digits > -19 \
            and cells.dropna().between(-2 ** 62, 2 ** 62).all():
        step = 10 ** -digits
        out = (cells.abs() + step // 2) // step * step
        return out.where((cells >= 0) | cells.isna(), -out).astype("Int64")
    out = pd.Series(half_up(cells.to_numpy("float64", na_value=np.nan),
                            digits), index)
    if digits >= 0:
        _say_rounded(out, [(given[0].words, given[0].cells())], ctx)
    return out


def half_up(x, digits: int):
    """Rounds as Excel does: a half goes away from zero, by the 15 digits a
    number is written with. 1.005 is held as 1.00499999999999989, and gives
    1.01 all the same."""
    import numpy as np

    scale = 10.0 ** abs(digits)
    with np.errstate(over="ignore", invalid="ignore"):
        size = np.abs(x) * scale if digits >= 0 else np.abs(x) / scale
        out = np.floor(size + np.minimum(size * 2.0 ** -51, 2.0 ** -5) + 0.5)
        out = out / scale if digits >= 0 else out * scale
    # From 2 ** 52 on a number has no decimals left to round.
    return np.copysign(np.where(size < 2.0 ** 52, out, np.abs(x)), x)


def _most(larger: bool):
    """The largest or the smallest in each row. A blank is passed over."""
    def work(given, index, ctx):
        filled = [one for one in given if one.sort != "blank"]
        sorts = {one.sort for one in filled}
        if not filled:
            return given[0].cells()
        if sorts & {"dates", "lengths"}:
            if len(sorts) > 1:
                one = filled[0]
                two = next(other for other in filled if other.sort != one.sort)
                raise FormulaError(
                    f"{one.by} compares values of one kind, and {one.words} "
                    f"{one.holds} where {two.words} {two.holds}" + (
                        ". Make a column of that date, and turn it into dates "
                        "with Convert Types first"
                        if sorts == {"dates", "text"} else ""))
            values = [one.cells() for one in filled]
            zoned = [getattr(one.dtype, "tz", None) is not None
                     for one in values]
            if len({*zoned}) > 1:
                one, two = (filled[zoned.index(has)] for has in (True, False))
                raise FormulaError(
                    f"{one.by} can't compare {one.words}, which has a time "
                    f"zone, with {two.words}, which has none")
        else:
            values = [_row_by_row(one.numbers(), index) for one in filled]
        out = values[0]
        for one in values[1:]:
            out, one = _alike(out, one)
            better = (one > out if larger else one < out).astype("boolean")
            out = out.where(~(better.fillna(False) | out.isna()).to_numpy(
                dtype=bool), one)
        _say_rounded(out, [(one.words, one.cells()[(cells == out).fillna(
            False).astype(bool)]) for one, cells in zip(filled, values)], ctx)
        return out
    return work


def _row_by_row(value, index):
    import pandas as pd

    return value if isinstance(value, pd.Series) else pd.Series(value, index)


#: All that str.split() takes for a space. Arrow's \s knows only a few.
_SPACES = ("[\t-\r\x1c-\x20\x85\xa0\u1680\u2000-\u200a\u2028\u2029\u202f"
           "\u205f\u3000]+")


def _change(how: str):
    def work(given, index, ctx):
        cells = _texts(given[0]).str
        if how == "trim":               # runs of spaces too, as in Excel
            return cells.replace(_SPACES, " ", regex=True).str.strip(" ")
        return getattr(cells, how)()
    return work


def _part(how: str):
    """left, right and mid. How many may be another column's to say."""
    def work(given, index, ctx):
        import pandas as pd

        cells = _texts(given[0])
        counts = [one.numbers() for one in given[1:]] or [1]
        # An empty text has nothing to take, whatever the count is.
        rows = ~(cells.isna() | (cells == "")).to_numpy(dtype=bool)
        for at, (one, count) in enumerate(zip(given[1:], counts)):
            least = 1 if how == "mid" and not at else 0
            if one.column:
                rows &= count.notna().to_numpy(dtype=bool)
            if (count[rows] < least).any() if one.column \
                    else not count >= least:
                raise FormulaError(
                    f"{how}() can't take {one.words}: it is below {least} in "
                    f"some row. Write max({one.words}, {least})"
                    if one.column else
                    f"{how}() can't take {one.words}. Write a number from "
                    f"{least} up")
        if not any(one.column for one in given[1:]):
            start, many = int(counts[0]) - 1, int(counts[-1])
            if how == "mid":
                return cells.str.slice(start, start + many)
            return cells.str.slice(-many) if how == "right" and many \
                else cells.str.slice(0, many)
        cut = {"left": lambda text, n: text[:n],
               "right": lambda text, n: text[-n:] if n else "",
               "mid": lambda text, a, n: text[a - 1:a - 1 + n]}[how]
        out = cells.where(cells == "").astype(object)
        out[rows] = [cut(text, *map(int, n)) for text, *n in zip(
            cells[rows], *(_row_by_row(count, index)[rows]
                           for count in counts))]
        return out.astype("str")
    return work


def _len(given, index, ctx):
    return _texts(given[0]).str.len().fillna(0).astype("int64")


def _isblank(given, index, ctx):
    """What *is empty* says in a condition."""
    from .conditions import blank

    return blank(given[0].cells())


def _date(part: str):
    def work(given, index, ctx):
        import pandas as pd

        from .dates import to_dates

        one = given[0]
        if one.sort == "blank":
            return pd.Series(pd.NA, index, dtype="Int64")
        if one.sort in ("truth", "lengths"):
            raise FormulaError(f"{one.by} needs dates, and {one.words} "
                               f"{one.holds}")
        when = to_dates(one.cells(), one.label, ctx)
        if when.isna().all():
            raise FormulaError(f"{one.by} needs dates, and nothing in "
                               f"{one.words} can be read as one")
        return getattr(when.dt, part).astype("Int64")
    return work


#: Those that make a text of their first value.
_OF_TEXT = ("left", "right", "mid", "len", "upper", "lower", "trim")

#: name: (fewest values, most values, how it is written, the function). The
#: words `and` and `or` can be written as functions too, as Excel has them.
FUNCTIONS = {
    "if": (2, 3, 'if(a > b, "yes", "no")', _if),
    "and": (1, None, "and(a > 1, b > 1)", None),
    "or": (1, None, "or(a > 1, b > 1)", None),
    "round": (1, 2, "round(price, 2)", _round),
    "min": (2, None, "min(price, 5)", _most(larger=False)),
    "max": (2, None, "max(price, 5)", _most(larger=True)),
    "upper": (1, 1, "upper(name)", _change("upper")),
    "lower": (1, 1, "lower(name)", _change("lower")),
    "trim": (1, 1, "trim(name)", _change("trim")),
    "left": (1, 2, "left(name, 3)", _part("left")),
    "right": (1, 2, "right(name, 3)", _part("right")),
    "mid": (3, 3, "mid(name, 2, 3)", _part("mid")),
    "len": (1, 1, "len(name)", _len),
    "isblank": (1, 1, "isblank(name)", _isblank),
    "coalesce": (2, None, "coalesce(price, 0)", _coalesce),
    "year": (1, 1, "year(date)", _date("year")),
    "month": (1, 1, "month(date)", _date("month")),
    "day": (1, 1, "day(date)", _date("day")),
}


# ------------------------------------------------------- what is wrong with it

def wrong_count(name: str, args: list, words=ast.unparse) -> str:
    """What to say if a function has too few values or too many, or "". numpy
    would write its answer into the second value of one that takes one."""
    if name in FUNCTIONS:
        least, most, example, _work = FUNCTIONS[name]
    elif name in PANDAS + _RARELY_USED:
        example = "arctan2(a, b)" if name == "arctan2" else f"{name}(a)"
        least = most = example.count(",") + 1
    else:
        return ""
    if least <= len(args) <= (most or len(args)):
        return ""
    takes = f"{least} value{'s' * (least > 1)}" if most == least else \
        f"{least} or {most or 'more'} values"
    said = f"{name}() takes {takes}, as in {example}, and has {len(args)}"
    if name in ("min", "max") and args:
        column = words(args[0]) if isinstance(args[0], ast.Name) else "a"
        said += (f". For the {'largest' if name == 'max' else 'smallest'} of "
                 f"a whole column write {column}.{name}()")
    if name in ("floor", "ceil", "log") and len(args) == 2:
        a, b = (words(one) if isinstance(one, (ast.Name, ast.Constant))
                else f"({words(one)})" for one in args)
        if name == "log":
            return f"{said}. For the logarithm to base {b} write " \
                   f"log({a}) / log({b})"
        # 0.3 / 0.1 is a little less than 3, which is what the round() is for.
        parts = f"{a} / {b}" if b.isdigit() else f"round({a} / {b}, 6)"
        said += f". For steps of {b} write {name}({parts}) * {b}"
    return said


def no_function(name: str) -> str:
    """There is no such function, and what to write in its place."""
    from difflib import get_close_matches

    known = [*FUNCTIONS, *PANDAS]
    near = [*get_close_matches(name.lower(), [*known, *INSTEAD], 1, 0.75), ""] \
        if name.lower() not in _NO_KIN else [""]
    return f"There is no function {name}() here. " + (
        INSTEAD.get(near[0]) or near[0] and f"Did you mean {near[0]}()?"
        or f"There are: {', '.join(known)}")


def no_dates_sum(words: str, column: str) -> str:
    """day + 30, as somebody from Excel types it, and what can do that."""
    return (f"A formula can't work out {words}, as {column} holds dates. The "
            f"Date Arithmetic step moves dates by days, weeks, months or "
            f"years, and finds how far apart two dates are")


def problem(tree) -> str:
    """What is wrong with a formula that can be read, as far as that shows
    without any values, or ""."""
    for node in ast.walk(tree):
        name = getattr(getattr(node, "func", None), "id", "")
        if isinstance(node, ast.IfExp):
            return _NOT_PYTHONS
        if name and not name.startswith(_FN) \
                and name not in PANDAS + _RARELY_USED:
            return no_function(name)
        if name and (wrong := wrong_count(name.removeprefix(_FN), node.args)):
            return wrong
        for sign, one in _needing_a_test(node, name):
            if isinstance(one, ast.Constant) and type(one.value) in (
                    int, float, str):
                return _no_test(sign, ast.unparse(one), "is text" if _is_text(
                    one) else "is a number")
    return ""


def _needing_a_test(node, name: str) -> list:
    """(the word, what stands there) for each place that takes a test."""
    if name in (_FN + "and", _FN + "or", _FN + "if"):
        word = name[len(_FN):]
        return [("if()", node.args[0])] if word == "if" else [
            (word, one) for one in node.args]
    if isinstance(node, ast.BoolOp):
        word = "and" if isinstance(node.op, ast.And) else "or"
        return [(word, group[0]) for group in _groups(node)
                if len(group) == 1]
    return [("not", node.operand)] if _is_logic(node) else []


_NOT_PYTHONS = 'Write if(a > b, "yes", "no")'


def reason(error: Exception, text: str, columns: dict, missing) -> str:
    """What pandas' error means, or "" where it says so itself. `missing(name)`
    says that there is no such column, and which one may be meant."""
    said = str(error)
    if isinstance(error, SyntaxError) or type(error).__name__ == "TokenError" \
            or "has no attribute 'visit_" in said:
        return unreadable(text, columns, missing)
    if "scalar only bool ops" in said:
        return ("There has to be a test on each side of and, or and &, as in "
                "a = 1 or a = 4")
    if "likely a datetime" in said or "Unknown datetime string" in said:
        return ('Dates are compared with a date in quotes, as in day = '
                '"2026-01-31", and not with a number or with TRUE. The Date '
                'Arithmetic step adds days to them')
    if "Can only use .dt accessor" in said:
        return ("What stands before .dt has to be held as dates. Turn its "
                "columns into dates with Convert Types first")
    if found := re.fullmatch(r"name '(.+)' is not defined", said):
        return missing(found[1])
    if found := re.fullmatch(r'"(\w+)" is not a supported function', said):
        return no_function(found[1])
    return _NOT_PYTHONS if said.startswith("'IfExp' nodes") else ""


def unreadable(text: str, columns: dict, missing=None) -> str:
    """Why this is no formula. Without `missing`, two words side by side are
    taken as one heading."""
    tokens = [(kind, token) for kind, token, _gap in _tokens(text)]
    depth = 0
    for kind, token in tokens:
        if kind == "text" and (len(token) < 2 or token[-1] != token[0]):
            return f"A quote is opened and not closed: {token}"
        depth += (token == "(") - (token == ")")
        if depth < 0:
            return "There is a ) too many"
    if depth:
        return "A ( is opened and not closed"
    run: list = []
    for kind, token in [*tokens, ("", "")] if missing else ():
        if kind == "name" and token.lower() not in (*_WORDS, "if", "else"):
            run.append(token)
            continue
        if len(run) > 1:
            names = [str(columns.get(name, name)) for name in run]
            return missing(" ".join(names)) if set(run) - set(columns) else \
                f"There is nothing between {names[0]} and {names[1]}"
        run = []
    signs = [token for _kind, token in tokens]
    if any(one == "%" and two in ("", ")", ",", *"+-*/") for one, two
           in zip(signs, [*signs[1:], ""])):
        return "A percentage is written as a number: 0.5 for 50%"
    if "else" in signs:
        return _NOT_PYTHONS
    if signs and (tokens[-1][0] == "sign" and signs[-1] not in ")]"
                  or signs[-1].lower() in _WORDS):
        return f"There is nothing after the {signs[-1]}"
    for word in filter(keyword.iskeyword, signs):
        if word in columns:
            return f"The heading {word} goes in backticks: `{word}`"
    return ("This can't be read as a formula. A heading with a sign in it, "
            "such as `price($)`, goes in backticks")
