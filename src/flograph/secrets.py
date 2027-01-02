"""Keys and passwords: which text is one, and keeping it where it belongs.

Two places a secret must not end up are a saved project, which is handed to
other people, and a message to an AI service. This module is what both ask:

- **`FromEnvironment`** is a key read from the environment. It is an ordinary
  string while a flow runs, but what gets saved is the variable's name.
- **`named(graph)`** is every secret the flow can reach through its .env file
  and the environment, and **`Watch`** looks for them in a stream of bytes on
  its way to disk.
- **`hide(text)`** replaces each secret it recognises in a piece of text with a
  mark, `<hidden 1>`, `<hidden 2>`, whose number is that secret's own, and
  **`put_back`** undoes that for text a model has edited, so a mark is never
  written over the password it stands for.

`hide` recognises a secret by *where it stands* (the password in
`scheme://user:password@host`, the value of an `Authorization` header or of a
field called `token`), by its *shape* (`ghp_…`, a private key), or because it
is *known* already. A password in the middle of a sentence is none of those,
so nothing built on this may promise that no password gets through.

Masking a password where it was typed and looking for it everywhere else are
two questions. "invoices" may well be somebody's password, but looked for in
the whole flow it would hide half of it, so a value that could be ordinary is
masked where it stands and nowhere else.

Not to be confused with the standard library's `secrets`, which makes random
tokens. Qt-free, and no pandas.
"""
from __future__ import annotations

import base64
import json
import os
import re
import string
import threading
from collections import Counter
from functools import cached_property, lru_cache
from typing import Any, Iterable, Mapping, NamedTuple, Optional
from urllib.parse import quote, quote_plus, unquote

MASK = "<hidden>"
#: What a secret is replaced with has a number too, except in a table's cells
MARK = re.compile(r"<hidden(?: \d{1,9})?>")
#: `Disclosure` leaves this where the name of a hidden column was
_COLUMN = "<column>"

#: A value shorter than this is masked where it was typed, but not looked for
#: anywhere else: "admin" and "1234" turn up in text that has nothing to do
#: with a password.
SHORTEST = 6


# ------------------------------------------------- a key from the environment

def provider_key(provider: str) -> str:
    """The environment variable an LLM step reads when its key box is blank."""
    return "ANTHROPIC_API_KEY" if provider == "anthropic" else "OPENAI_API_KEY"


class FromEnvironment(str):
    """A key read from an environment variable: `FromEnvironment("NAME")`.

    An ordinary `str` for whoever uses it. Pickled, it is only the variable's
    name, and loading it reads the environment of the machine it is loaded on:
    "" when the variable is not set there, which the LLM steps report as "no
    API key" just as they do for a blank box.
    """

    name: str

    def __new__(cls, name: str) -> "FromEnvironment":
        self = super().__new__(cls, os.environ.get(name, "").strip())
        self.name = name
        return self

    def __reduce_ex__(self, _protocol):
        return FromEnvironment, (self.name,)

    # Nothing in it can change, so a copy is the same object. Going through
    # __reduce_ex__ instead would read the environment a second time.
    def __copy__(self) -> "FromEnvironment":
        return self

    def __deepcopy__(self, _memo) -> "FromEnvironment":
        return self

    def __repr__(self) -> str:
        """The name, not the key: a config that is printed or shown on a card
        goes through here."""
        return f"FromEnvironment({self.name!r})"


def scrub(node, outputs):
    """An LLM Config's saved result without the key an older flograph left in
    it, or `outputs` itself when there is nothing to do.

    With its key box blank, the step used to put the key it had found in the
    environment into its result as plain text, and the result is saved.
    """
    if node.type_id != "flograph.ai.llm_config" or not isinstance(outputs, dict):
        return outputs
    if str(node.params.get("api_key") or "").strip():
        return outputs          # typed on the step, so it is in the file anyway
    cleaned = {}
    for port, config in outputs.items():
        if not isinstance(config, dict) or config.get("kind") != "llm_connection":
            continue
        key = config.get("api_key")
        if isinstance(key, str) and key and not isinstance(key, FromEnvironment):
            provider = config.get("provider") or node.params.get("provider") \
                or "anthropic"
            cleaned[port] = {
                **config, "api_key": FromEnvironment(provider_key(provider))}
    return {**outputs, **cleaned} if cleaned else outputs


# ------------------------------------------------------ names that give it away

_WORD = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|[A-Z]|\d+")

# What a name says about its value, from "nothing" up. The surer the name, the
# less the value itself has to look like a secret: see `_MASKED_FROM`.
_NO, _MAYBE, _LIKELY, _KEY, _SECRET, _PASSWORD = range(6)

_PASSWORDS = ("password", "passwd", "passphrase", "passcode",
              "pwd", "pswd", "passwort")
_KEYS = ("apikey", "accesskey", "secretkey", "privatekey", "apitoken",
         "accesstoken", "authtoken", "bearertoken")
# In a table of words, a contract or a shop these are ordinary columns
_LIKELY_WORDS = frozenset({
    "passwords", "token", "pw", "sig", "signature", "jwt", "cookie", "cookies",
    "credential", "credentials", "creds", "authorization", "authorisation",
    "bearer"})
_MAYBE_WORDS = frozenset({
    "pass", "key", "keys", "auth", "session", "sessionid", "sid", "appid"})
_ALSO_PASSWORDS = frozenset({"psw", "pword", "passw", "passwrd"})
_NOT_THOSE = frozenset({
    "compass", "bypass", "surpass", "trespass", "overpass", "underpass",
    "encompass", "lowpass", "highpass", "bandpass", "allpass", "multipass",
    "monkey", "turkey", "donkey", "hockey", "whiskey", "jockey", "hotkey"})
# A key or a token, said to be one that opens something. `account_key` and
# `client_key` are not here: in a warehouse those are columns.
_OPENS = frozenset({
    "api", "access", "secret", "private", "signing", "encryption", "master",
    "shared", "storage", "function", "functions", "webhook", "deploy", "ssh",
    "admin"})
_OPENS_TOKEN = _OPENS | {"auth", "bearer", "refresh", "personal", "bot",
                         "security"}
_IN_A_TABLE = frozenset({
    "sort", "primary", "foreign", "partition", "group", "join", "composite",
    "surrogate", "natural", "row", "index", "cluster", "dist", "unique",
    "project", "object", "issue", "customer", "order", "tracking", "lookup",
    "merge", "dedupe", "business"})
_LOGINS = frozenset({
    "db", "user", "usr", "auth", "smtp", "ftp", "sftp", "ssh", "admin",
    "root", "login", "mail", "email", "imap", "proxy", "http", "my", "sql",
    "mysql", "pg", "postgres", "redis", "mongo", "database", "server",
    "service", "wifi", "ldap", "basic"})
# `token_url`, `password_file` and `key_name` are about a secret, not one.
_ABOUT = frozenset("""
    about address addresses age agent alg algorithm align always askpass at
    attempt attempts audience authentication auth avg box budget button by
    category change changed changes channel chars characters class code col
    color colour column columns comment context count counts created css date
    day days description dict dir directory disabled distribution domain
    email embedding enabled endpoint env environment error example exception
    expiration expired expires expiry failed failure family field file files
    filter first flag folder form format frequency from grade group header
    heading height help hint holder home host hostname icon id ids image in
    index input invalid is issue issued issuer issues kind label last len
    length level lifetime limit limits link list manager map mask max mean
    method min missing mode modified month name names needed never next note
    notes of on optional order owner page parallelism path pattern pct per
    percent placeholder policy port position prefix price prompt
    protected protection provider rank rate ratio realm ref reference regex
    region required reset resets revoked ring row rows rule rules sample
    scheme scope score screen seen server set size sock socket sort source
    spark state status store strength style sum symbol table tenant
    text time timeout title to total ttl type types updated uri url usage
    used user username valid value values vault verified version visible vs
    warning width window with without wrap year""".split())
# `password_prod` and `password_old` are passwords all the same
_WHICH = frozenset({
    "old", "new", "prod", "production", "test", "dev", "live", "staging",
    "uat", "main", "admin", "root", "db", "local", "remote", "secondary",
    "backup", "stage", "previous", "again", "confirm", "plain", "raw", "encoded"})
# `password_email` is the one for sending mail, or a yes or no about sending it
_WHOSE = frozenset({"user", "server", "host", "email"})
_ASKS_ABOUT = frozenset({
    "has", "is", "must", "max", "min", "num", "no", "count", "show", "hide",
    "require", "requires", "avg", "mean", "forgotten"})
_DOES_SOMETHING = frozenset({
    "reset", "forgot", "change", "changed", "missing", "invalid", "wrong",
    "expired", "lost"})


def _words(name: str) -> list[str]:
    words = [w.lower() for w in _WORD.findall(name)]
    while len(words) > 1 and words[-1].isdigit():
        words.pop()                 # password2 is a password
    return words


def _word_says(word: str, before: str) -> int:
    """What one word of a name says, with the one `before` it."""
    if word in _NOT_THOSE:
        return _NO
    if word.endswith(_PASSWORDS) or before + word in _PASSWORDS \
            or word in _ALSO_PASSWORDS:
        return _PASSWORD
    if word.endswith(("secret", "secrets")):
        return _SECRET
    if word.endswith(_KEYS):
        return _KEY
    if word in ("key", "keys"):
        return _SECRET if before == "secret" else _KEY if before in _OPENS else \
            _NO if before in _IN_A_TABLE else _MAYBE
    if word == "token" and before in _OPENS_TOKEN:
        return _KEY
    if word in _LIKELY_WORDS or word.endswith(("token", "pw")):
        return _LIKELY
    if word in _MAYBE_WORDS or word.endswith("key"):
        return _MAYBE
    if word.endswith("pass"):       # `dbpass`
        return _PASSWORD if word[:-4] in _LOGINS else _LIKELY
    return _NO


@lru_cache(maxsize=4096)
def _name_says(name: str) -> int:
    """How surely what goes by this name is a secret."""
    words = _words(name)
    if not words or words[0] in _ASKS_ABOUT:
        return _NO
    for at in range(len(words) - 1, -1, -1):
        before = words[at - 1] if at else ""
        says = _word_says(words[at], before)
        if says != _NO:
            break
        if words[at] in _WHOSE and at and _word_says(
                before, words[at - 2] if at > 1 else "") >= _LIKELY:
            says = _LIKELY          # only if the value looks it
            break
        if words[at] in _ABOUT:
            return _NO
    else:
        return _NO
    if words[at] == "pass" and at and " pass" not in name.lower():
        # `db_pass`; not "Bus pass", and `first_pass` only if it looks it
        says = _PASSWORD if before in _LOGINS else _LIKELY
    if says == _MAYBE and name[:2].lower() == "x-":
        says = _KEY
    if says == _KEY and "-" in name:
        says = _SECRET              # how headers are written: X-Tenant-Key
    if not _WHICH.issuperset(words[at + 1:]):
        says = _KEY if says == _PASSWORD else says - 1
    if words[0] in _DOES_SOMETHING:
        says = min(says, _LIKELY)
    return says


# What each one is, in a list of them that goes by whose it is:
# `PASSWORDS = {"prod": …, "test": …}`
_EACH = {"passwords": "password", "credentials": "password",
         "creds": "password", "logins": "password", "secrets": "secret",
         "tokens": "token", "keys": "api_key"}


def _each(name: str) -> tuple[str, int]:
    """`(what each value in a list by this name is, how much it has to look
    like one)`, or `("", …)` when it holds no secrets."""
    last = (_words(name) or [""])[-1]
    if last == "keys" and _name_says(name) < _KEY:
        return "", _NOTHING
    # `tokens` are pieces of a text more often than keys
    return _EACH.get(last, ""), _RANDOM if last == "tokens" else _MIXED


def _whose(name: str) -> bool:
    """Whether a name in such a list is whose password it is, and not one of
    its own, like `url`. `server1` is whose it is."""
    return _name_says(name) == _NO and (
        name[-1:].isdigit() or _ABOUT.isdisjoint(_words(name)[-1:]))


def is_secret_name(name: str) -> bool:
    """Whether a setting, field or column by this name holds a secret,
    whatever its value looks like."""
    return _name_says(name or "") >= _KEY


def is_secret_column(name: str, kind: str = "text") -> bool:
    """Whether a column of a table holds secrets, going by its name and by
    what `kind` of values it has. Dates and yes/no are about a password, and
    a number called `access_key` joins two tables."""
    says = _name_says(name or "")
    if kind in ("bool", "datetime", "duration"):
        return False
    return says >= (_SECRET if kind in ("integer", "number") else _KEY)


def is_secret_value(name: str, value: str) -> bool:
    """Whether `value` is a secret, given the name it goes by."""
    return _verdict(_name_says(name or ""), value, name=name)[0]


def is_secret_cell(column: str, value: str) -> bool:
    """Whether one cell is a secret, in a column whose name leaves it open:
    `token` and `cookie`, but not `customer_key`."""
    says = _name_says(column or "")
    return says >= _LIKELY and _looks(value[:2000]) == _RANDOM \
        and not _computed(column, value)


def about_headers(name: str) -> bool:
    """Whether a setting holds HTTP headers, where any `…key` is a key."""
    return not {"header", "headers", "cookie", "cookies"}.isdisjoint(
        _words(name or ""))


_ENV_WORDS = frozenset({"dsn", "webhook", "cred", "pat"})
_ENV_PARTS = ("pass", "pwd", "secret", "token", "key", "cred")


def _env_name_says(name: str) -> int:
    """`_name_says` for an environment variable, where the net is wider: they
    are written `MYTOKEN` as often as `MY_TOKEN`, a bare KEY is a key, and
    CLIENT_SECRET_VALUE is what Azure calls the secret itself."""
    if name.upper() in ("PWD", "OLDPWD"):
        return _NO                  # the working directory, on every shell
    words = _words(name)
    if words[-2:] == ["key", "id"]:
        words.pop()                 # AWS_ACCESS_KEY_ID goes with its secret
    says = _name_says("_".join(words))
    if says >= _LIKELY:
        return says
    words = [w for w in words if w not in _NOT_THOSE]
    if any(w in _ENV_WORDS or _word_says(w, before) != _NO
           for before, w in zip([""] + words, words)):
        return _LIKELY
    return _MAYBE if any(part in w for part in _ENV_PARTS for w in words) \
        else _NO


def _is_env_secret(name: str, value: str) -> bool:
    """Whether a line of the secrets file is a secret, going by its name.
    The file holds ordinary settings too, and S3_KEY=raw/2024/orders.csv or
    KEY_ACCOUNT=Acme Stores Ltd would leave every result about them out of
    the project: the less the name says, the more the value has to."""
    says = _env_name_says(name)
    if says >= _SECRET:
        return not _everyday(value)
    if says == _NO or _SPACE.search(value) or _everyday(value) \
            or _A_PATH.fullmatch(value) or _computed(name, value):
        return False
    if _ADDRESS.match(value):       # a webhook's address is the key to it
        return "webhook" in _words(name) and re.search(
            r"\w/\w", value) is not None
    if says == _KEY:
        return re.fullmatch(r"[A-Za-z]\w*[_.][\w.]*", value) is None \
            or _scrambled(value)
    if _UUID.fullmatch(value) and _name_says(name) == _NO:
        return False                # AUTH_TENANT
    return _looks(value) == _RANDOM or says == _LIKELY and _scrambled(value)


# ------------------------------------------------------ what a value looks like

# One character that no text holds stands for a mask while text is searched,
# so that its brackets neither end an address nor are taken for a password...
_HELD = "\ufdd0"
# ...and another for each character of an f-string's `{…}`, which is code.
_CODE_IN_TEXT = "\ufdd1"
# A mark as a model may write it: escaped for HTML, Markdown, JSON or an
# address, or with a word of its own.
_MARK_LIKE = re.compile(
    r"(?:\\?<|&lt;|&#0{0,4}60;|&#x0{0,4}3c;|%3C|\\u003c|\\x3c)\s{0,9}hidden"
    r"(?:[\s_#:.+\-]|%20|&nbsp;|(?<![a-z])[a-z]{1,12}(?![a-z])){0,9}"
    r"(\d{1,9})?\s{0,9}/?\s{0,9}"
    r"(?:\\?>|&gt;|&#0{0,4}62;|&#x0{0,4}3e;|%3E|\\u003e|\\x3e)", re.IGNORECASE)

# Lengths are bounded throughout: a line can be a megabyte of brackets.
_REF = re.compile(r"\$\{\{[^}\n]{0,200}\}\}|[$%]\{[^}\n]{0,200}\}"
                  rf"|{_CODE_IN_TEXT}+")
# `{password}`, `$DB_PASSWORD`, `$(cat file)`, `%(token)s`, `:pw`,
# `<your token>`
_STAND_IN = re.compile(
    r"\{([\w.]*)(?:![rsa])?(?::[\w.,<>^+%\-]{0,9})?\}|\$(\w+)|\$\([^\n]*\)()"
    r"|%(\w+)%|%\((\w+)\)s|:(\w+)|<([\w \-]+)>")
_CALLED_HERE = re.compile(
    r"\{[A-Za-z_][\w.]*(?:\([^{}?^!#$&@;]*\)|\[[^{}?^!#$&@;]*\])(?:\.\w+)*\}")
_BLANKED = re.compile(r"\*{3,}|•{3,}|[xX]{3,}|\.{3}|…|%s|\?")
_NOTHING_WORDS = frozenset("""
    none null nil true false yes no on off undefined unknown required optional
    missing expired enabled disabled default empty blank valid invalid set
    unset hidden ok n/a tbc""".split())

# What a value looks like, from "says nothing" up
_NOTHING, _WORDS, _CODE, _MIXED, _RANDOM = range(5)
# How much a value has to look like a secret for a name to make it one, and
# for it to be worth looking for in the rest of the flow. Masking it where it
# stands costs Flo one word. Looking for it everywhere may cost it a column's
# name, so that asks for more: nothing that could be ordinary.
_MASKED_FROM = {_MAYBE: _RANDOM, _LIKELY: _MIXED, _KEY: _CODE,
                _SECRET: _WORDS, _PASSWORD: _WORDS}
_SOUGHT_FROM = {_LIKELY: _RANDOM, _KEY: _MIXED, _SECRET: _MIXED,
                _PASSWORD: _MIXED}

# Ordinary, whatever it stands beside: a small number, a type, a colour
_PLAIN = re.compile(r"""
    [£$€]?[-+]?\d{1,2} | \d+(?:\.\d+)?[ ]?%
  | \d+(?:\.\d+)?[ ]?(?:px|pt|r?em|m?s|[kmg]b|m?l|k?g|[cmk]?m|days?|hours?
      |mins?|minutes?|chars?|characters?)
  | (?:(?:u?int|float|datetime|timedelta|complex|bytes)\d{0,3}|bool|boolean
      |str|string|text|object|category|number|integer|double|date|time
      |timestamp|n?varchar2?|n?char|numeric|decimal|bigint|binary|uuid|json)
      (?:\[[^\]]*\]|\([\d, ]*\))?
  | \#[0-9a-f]{3,8} | tab:\w+ | rgba?\([^)]*\)
  | (?:bg|fg|row|icon|colou?r|align|width)[ =:]+[^\s^~|$&@?<>\[\]][^^~|$&@?<>\[\]]*
""", re.VERBOSE | re.IGNORECASE)
# `<pad>`, `[UNK]`: ordinary, unless what is inside is not
_WRAPPED = re.compile(r"!?\[+[^\[\]]*\]+|</?[^<>]*>")
_ODD_SIGNS = re.compile(r"[^\w\s\[\]<>/!.,:\"'\-]")
# Ordinary too, but some people's password is a date
_COUNTED = re.compile(r"""
    [£$€]?[-+]?\d[\d,]*[.,]\d+[ ]?%?
  | (?:19|20)\d\d-?[01]\d-?[0-3]\d(?:[T ][\d:.]+Z?)? | \d\d?/\d\d?/\d{2,4}
  | \d\d?:\d\d(?::\d\d)? | [\w. ]{0,20}[<>]=?[ ]?[\d.]+
""", re.VERBOSE)
_COLOURS = frozenset("""
    red green blue amber orange yellow purple pink brown black white grey gray
    navy teal gold silver maroon olive cyan magenta crimson tomato""".split())
_PATTERN = re.compile(r"\\{1,2}[wdsWDS][+*{)\]]|\\{1,2}b|\(\?|\(\.[*+]|\[\^"
                      r"|\[[^\]\s]{1,40}\][+*?{]")
# A whole one, and not a password with a piece of one in it
_ONLY_A_PATTERN = re.compile(
    r"(?:[\^(\[]|\\[wdsWDSb]|\.[*+]).*(?:[$)+*?}\]]|\\[wdsWDSb])", re.DOTALL)
_TEMPLATE = re.compile(r"\{\{.*\}\}.*|\{\{[\s#/>]*[A-Za-z_. ]*", re.DOTALL)
_ADDRESS = re.compile(r"[A-Za-z][\w+.\-]{0,30}://")
_EMAIL = re.compile(r"[\w.+\-]+@[\w\-]+(?:\.[\w\-]+)+")
_A_PATH = re.compile(r"(?:[A-Za-z]:)?[\\/~.]{1,2}[\w.\-]*(?:[\\/]+[\w. \-]+)+"
                     r"|[/~.]{1,2}[a-z_]+\d{0,2}")
_IDENTIFIER = re.compile(r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*")
# `b.token`, `lower(word)`, `row["x"]`, `a + b`, written without quotes
_EXPRESSION = re.compile(
    r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)+|\[\w+\]\.\[\w+\]"
    r"|[A-Za-z_][\w.]*[(\[](?:.*[)\]]|[\w\s,.:\"'=(\[]*)"
    r"|.*[^ ] (?:[+\-*/|<>=]|\|\||[<>!=]=) [^ ].*", re.DOTALL)
# Said about a password, never in one
_TALK = frozenset("""
    must should be is are was least most characters your see ask same enter
    not if when which please stored kept sent needed required optional given
    changes expires blank empty then press click read reads reading
    of or for your too used""".split())
_UUID = re.compile(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")
_RUNS = re.compile(r"[A-Z]?[a-z]+|[A-Z]+|\d+")
_NOT_RANDOM = re.compile(r"[A-Z]?[a-z]{4,}|(?:19|20)\d{6}")
_SPACE = re.compile(r"\s")
_BETWEEN = re.compile(r"[-_./\\:+,=~]+")
# What a contract's address or a checksum is
_ON_CHAIN = re.compile(r"0x(?:[0-9a-fA-F]{40}|[0-9a-fA-F]{64})")
_CHECKSUM = re.compile(r"(?:[0-9a-fA-F]{32}){1,2}|[0-9a-fA-F]{40}")


def _computed(name: str, value: str) -> bool:
    """Random to look at, and no secret: the address of a token on a
    blockchain, or the checksum in a column called `signature`."""
    value = value.strip()
    if _ON_CHAIN.fullmatch(value):
        return _name_says(name or "") < _KEY
    return _CHECKSUM.fullmatch(value) is not None \
        and _words(name or "")[-1:] in (["signature"], ["sig"])


def _scrambled(value: str) -> bool:
    """Letters and digits by turns, as in `Tr0ub4dor` and unlike `sales2024`
    or `customer_id2`."""
    return any(len(piece) >= 5 and not piece.isalpha()
               and len(_RUNS.findall(piece)) >= 3
               for piece in re.split(r"[\W_]+", value))


def _piece_looks(piece: str) -> int:
    """What one piece of a value, with nothing between its letters, is like."""
    has_digit = any(c.isdigit() for c in piece)
    if piece.isalpha():
        runs = _RUNS.findall(piece)
        return _RANDOM if len(piece) >= 16 and len(runs) * 3 > len(piece) \
            else _WORDS
    if piece.isdigit():
        return _WORDS
    runs = _RUNS.findall(piece)
    if len(piece) >= 12 and len(runs) >= 3 and len(
            re.sub(r"[\W_]", "", _NOT_RANDOM.sub("", piece))) >= 10:
        return _RANDOM
    if piece.isalnum():             # `S1`, `E09000001`; `FAKE1`
        return _CODE if len(piece) < 5 or re.fullmatch(
            r"[A-Za-z]{1,3}\d+|\d+[A-Za-z]{1,3}", piece) else _MIXED
    if re.fullmatch(r"[^\W\d_]+['’&][^\W\d_]+", piece):
        return _WORDS               # don't, R&D
    return _MIXED if len(piece) >= (5 if has_digit else 8) else _CODE


@lru_cache(maxsize=8192)
def _looks(value: str, quoted: bool = True, sure: bool = False) -> int:
    """How much a value looks like a credential, and not like a word, the
    name of a column, a number, a date or a piece of code. `sure` is for one
    that goes by the name of a password: those hold brackets and dates too."""
    value = value.strip()
    spaced = _SPACE.search(value) is not None
    talks = spaced and not _TALK.isdisjoint(
        re.findall(r"[a-z]+", value.lower()))
    if _HELD in value:
        return _NOTHING if talks else _MIXED
    value = _REF.sub("", value).strip()
    if not value or value.lower().strip(".?!") in _NOTHING_WORDS \
            or _BLANKED.fullmatch(value) or not any(map(str.isalnum, value)):
        return _NOTHING
    odd = sure and _scrambled(value)
    if _PLAIN.fullmatch(value.rstrip(";,")) or _ADDRESS.match(value) \
            or not odd and _TEMPLATE.fullmatch(value) \
            or not odd and _WRAPPED.fullmatch(value) \
            and not (sure and _ODD_SIGNS.search(value)) \
            or not (sure and (quoted or value.isdigit())) \
            and _COUNTED.fullmatch(value) \
            or not odd and _PATTERN.search(value) and not (
                sure and not _ONLY_A_PATTERN.fullmatch(value)):
        return _NOTHING
    if not quoted and not odd and _EXPRESSION.fullmatch(value) \
            and max(map(_piece_looks, _BETWEEN.split(value))) < _RANDOM:
        return _NOTHING
    if spaced:
        return _NOTHING if talks else _WORDS
    value = value.strip(".,;:!?()<>\"'`|") or value
    if _EMAIL.fullmatch(value):
        return _WORDS
    if _UUID.fullmatch(value):
        return _MIXED
    pieces = [p for p in _BETWEEN.split(value) if p]
    if not pieces:
        return _WORDS
    best = max(map(_piece_looks, pieces))
    if best < _RANDOM and not odd and _A_PATH.fullmatch(value):
        return _NOTHING
    if len(pieces) == 1 or best == _RANDOM:
        return best
    if any(len(_RUNS.findall(p)) >= 3 and _piece_looks(p) == _MIXED
           for p in pieces):
        return _MIXED
    # `region_2024` is a name; `ACC-2024-001` is a code
    if _IDENTIFIER.fullmatch(value) is None:
        return _CODE if any(map(str.isdigit, value)) else _WORDS
    # `password_hash` is what another column is called
    about = _words(value)[-1:]
    return _NOTHING if about and about[0] in _ABOUT | {"hash"} else _WORDS


# A word, a name such as `order_date`, or two words: `North-West`. Three or
# more with a dash between are how a password manager writes a passphrase.
_EVERYDAY = re.compile(
    r"[A-Za-z]?[a-z]{0,14}|[A-Z]{1,14}|[A-Za-z]+[.\-][A-Za-z]+"
    r"|[A-Za-z]+(?:_[A-Za-z]+)+|\d{1,8}")
# Two letters that no word has side by side
_NO_PAIR = re.compile(
    r"(?=b[hkqwxz]|c[bfgjqvx]|d[kqx]|f[bhjkqvwxz]|g[jkqvwxz]|h[cghjkpqvwxz]"
    r"|i[wy]|j[^aeiou]|k[chjqvxz]|l[hqxz]|m[ghjqvwxz]|nq|p[jqxz]|q[^u]|r[xz]"
    r"|sg|t[jq]|u[hjquvwy]|v[^aeioury]|w[bcfgjkmpquvxz]|x[bgjknqruwxz]"
    r"|y[hjkquxy]|z[^aeiouyz])")


def _everyday(value: str) -> bool:
    """Whether a password is one that turns up in text that has nothing to do
    with it: a word, a name, a number, a date. It is masked where it was
    typed, and never looked for anywhere else."""
    value = value.strip()
    if _PLAIN.fullmatch(value) or _COUNTED.fullmatch(value):
        return True
    return _EVERYDAY.fullmatch(value) is not None \
        and len(_NO_PAIR.findall(value.lower())) < 2


def _verdict(says: int, value: str, quoted: bool = True,
             need: int = _NOTHING, name: str = "") -> tuple[bool, bool]:
    """`(is it a secret, is it worth looking for elsewhere)` for a value whose
    name `says` that much."""
    if says == _NO:
        return False, False
    value = value.strip()[:2000]
    looks = _looks(value, quoted, says >= _SECRET)
    spaced = _SPACE.search(value) is not None
    if looks < max(_MASKED_FROM[says], need) or (
            spaced and says != _PASSWORD):
        return False, False
    if says < _PASSWORD and (_computed(name, value)
                             or value.lower() in _COLOURS):
        return False, False         # {"Secret": "red"}
    if says == _KEY and not _scrambled(value) and looks < _RANDOM:
        return True, False          # X-Dataset-Key: sales2024
    return True, (looks >= _SOUGHT_FROM.get(says, _RANDOM + 1)
                  and not re.search(r"[\s()\[\]{}]", value)
                  and not _everyday(value))


def _stand_in(value: str, anything: bool = False) -> bool:
    """Whether what stands where a secret would is only a stand-in for one: a
    `${env:NAME}` reference, `{password}`, `None`. `anything` takes any name
    between braces for one."""
    value = value.strip()
    if not value or value.lower() in ("none", "null") \
            or _BLANKED.fullmatch(value):
        return True
    if not _REF.sub("", value).strip() or _CALLED_HERE.fullmatch(value) \
            and not _scrambled(value):
        return True
    match = _STAND_IN.fullmatch(value)
    if match is None:
        return False
    asked = next((g for g in match.groups() if g is not None), "")
    return not asked or asked.isdigit() or _name_says(asked) != _NO \
        or (anything and value[0] == "{")


def only_refers(value: str) -> bool:
    """Whether a value is nothing but `${env:NAME}` and `${name}`."""
    return "${" in value and not _REF.sub("", value).strip()


# ------------------------------------------------------- text that gives it away

# Run over every string that goes out: no match, nothing to find. These three
# are looked for in `_lowered` text and begin with plain letters, which is what
# lets `re` skip along quickly; ignoring case it cannot.
_SHAPE_WORDS = (
    r"bearer|basic|sk-|[sr]k_|gh[pousr]_|github_pat_|glpat-|xox|akia|asia|aiza"
    r"|hf_|pypi-|npm_|sg\.|dapi|dop_v1_|shp|ya29\.|eyj|hooks\.slack|discord"
    r"|webhook\.office|api\.telegram|-u[\s\"'=]|--user|identified by|-----begin")
# The piece of a name that makes it worth reading the rest of it
_TELL_WORDS = (r"pass|pwd|pswd|secret|token|key|auth|cookie|cred|bearer|jwt"
               r"|session|appid|pw|sig|sid|code=")
_TELL = re.compile(_TELL_WORDS)
_SHAPE_HINT = re.compile(_SHAPE_WORDS.replace("[sr]k_", "sk_|rk_").replace(
    "gh[pousr]_", "ghp_|gho_|ghu_|ghs_|ghr_"))
_HINT = re.compile(
    rf"://|{_TELL_WORDS}|login|decrypt|{_SHAPE_HINT.pattern}"
    r"|@(?://)?[\w.\-]{1,80}:\d{4}")
_TO_LOWER = {c: c + 32 for c in range(ord("A"), ord("Z") + 1)}


def _lowered(text: str) -> str:
    """`text` in small letters, each where it was."""
    low = text.lower()
    return low if len(low) == len(text) else text.translate(_TO_LOWER)


class _Found(NamedTuple):
    start: int
    end: int
    seek: bool                  # worth looking for in the rest of the flow
    # For the password of an address, the address without it: `put_back`
    place: Optional[tuple] = None


def _pieces(text: str, start: int, end: int, seek: bool = False,
            place: Optional[tuple] = None) -> list[_Found]:
    """What to mask between two points: all of it but the `${…}` references,
    which are not secret and are what Flo needs to see."""
    while end > start and text[end - 1] in " \t\r":
        end -= 1
    if _stand_in(text[start:end], anything=place is not None):
        return []
    out, at = [], start
    for ref in _REF.finditer(text, start, end):
        out.append((at, ref.start()))
        at = ref.end()
    whole = at == start
    out.append((at, end))
    return [_Found(a, b, seek and whole, place) for a, b in out
            if re.search(r"[^\s;,=&:]", text[a:b])]


# -- an address

_SCHEME_BEFORE = re.compile(r"[A-Za-z][A-Za-z0-9+.\-]*\Z")
_ADDRESS_STOPS = re.compile(r"[\s\"'`]")
_PATH_STARTS = re.compile(r"[/?#]")
_HOST = re.compile(r"[^/?#\s\"'`]*")
_WEB = frozenset({"http", "https", "ws", "wss"})
_NO_LOGIN = frozenset({"file", "data", "app", "page", "blob", "github"})
_LOGIN_USER = re.compile(
    r"(?>\$\{[^}\n]{0,200}\}|\{[^}\n]{0,200}\}|[^:/?#@])*")
# What follows the host in most addresses. Not one with a letter or a digit
# right after it, which begins a password: `:8080abc@`.
_A_PORT = re.compile(
    rf"(?:\d{{1,5}}|<?port>?|%[ds]|(?:\$?\{{[^{{}}\n]{{0,200}}\}})+"
    rf"|{_CODE_IN_TEXT}+)?(?![A-Za-z0-9])", re.IGNORECASE)
# `:1433;databaseName=…`, `h1:1,h2:2`, `:5432/shop?user=…`: how JDBC and
# MongoDB go on after a port, and no password does
_PAST_A_PORT = re.compile(r"\d{2,5}(?:[;,]|/[^@]*\?)")
# `bob/password@db:1521/orcl`, which Oracle's own tools take
_AT_A_PORT = re.compile(r"@(?://)?([\w.\-]{1,80}):\d{4,5}[/:]\w")
_SLASHED = re.compile(r"(?:\A|[\s\"'`:=(,])([\w.$#\-]{1,60})/([^\s\"'`@]{1,99})\Z")


def _addresses(text: str) -> list[tuple[int, str, int]]:
    """`(where it begins, scheme, where what follows :// begins)` for each
    address. Found from its `://` backwards: looking for the scheme first
    takes for ever over a long run of letters, like a picture in base64."""
    out, at = [], text.find("://")
    while at >= 0:
        since = max(0, at - 40)
        scheme = _SCHEME_BEFORE.search(text[since:at])
        if scheme is not None:
            out.append((since + scheme.start(), scheme.group().lower(), at + 3))
        at = text.find("://", at + 3)
    return out


def _in_addresses(text: str) -> list[_Found]:
    """The password in each `scheme://user:password@host`."""
    out = []
    addresses = _addresses(text)
    for index, (begin, scheme, start) in enumerate(addresses):
        if scheme in _NO_LOGIN or text[start:start + 1] == "[":
            continue
        end = addresses[index + 1][0] if index + 1 < len(addresses) \
            else len(text)
        stop = _ADDRESS_STOPS.search(text, start, end)
        end = stop.start() if stop else end
        user_end = _LOGIN_USER.match(text, start, end).end()
        user = text[start:user_end]
        after = text[user_end:min(user_end + 1, end)]
        if len(user) >= 16 and _looks(user) == _RANDOM and (
                after == "@" or after == ":" and "@" in _HOST.match(
                    text, user_end, end).group()):
            # https://<token>@github.com: the user name is the key
            out += _pieces(text, start, user_end, True, ("login", scheme))
        if after != ":":
            continue
        first = user_end + 1
        is_port = _A_PORT.match(text, first, end) is not None
        if not is_port and not index and "\n" not in text.strip() \
                and not text[:begin].strip():
            # the whole setting is one address, so a space or a quote in it
            # belongs to a password nobody encoded
            end = len(text)
        path = _PATH_STARTS.search(text, first, end)
        path_at = path.start() if path else end
        # A password may itself hold an @ or a /, typed as it is. The last @
        # is the safe one to go by, except in a web address, whose path and
        # query often have one of their own.
        at = text.rfind("@", first, end)
        if scheme in _WEB:
            in_host = text.rfind("@", first, path_at)
            at = in_host if in_host >= 0 or is_port else at
        elif _PAST_A_PORT.match(text, first, end):
            continue
        if at < 0:
            # Cut short before its @, as in a long error? Only if it could
            # not be anything else.
            cut = text[first:path_at]
            if not is_port and _looks(cut) >= _MIXED \
                    and not re.search(r"[(){}\[\]<>\\]", cut):
                out += _pieces(text, first, path_at, False,
                               ("address", scheme, user, ""))
            continue
        host = _HOST.match(text, at + 1).group() if at < end else ""
        password = text[first:at]
        seek = not _everyday(password) and password != user \
            and password.lower() not in scheme
        out += _pieces(text, first, at, seek, ("address", scheme, user, host))
    for found in _AT_A_PORT.finditer(text):
        since = max(0, found.start() - 170)
        login = _SLASHED.search(text[since:found.start()])
        if login is not None and "://" not in text[since:found.start()]:
            out += _pieces(text, since + login.start(2), found.start(),
                           not _everyday(login.group(2)),
                           ("address", "", login.group(1), found.group(1)))
    return out


# -- a field: `name: value`, `name=value`, `"name": "value"`

_NAME_CHARS = string.ascii_letters + string.digits + "_.-"
_NAME_REST = re.compile(r"[\w.\-]{0,60}")
_WORD_BEFORE = re.compile(r"(?<![\w.\-])[A-Za-z]{1,20} \Z")
# What sets a name apart from its value, after up to three words of its own:
# "password (prod):", "Password for bob =". A bare space will do before a
# quote: `PASSWORD 'x'`.
_AFTER_NAME = re.compile(
    r"(?P<shut>\\{0,8}[\"'`*]{1,3}\]?|[*_]{1,3}|\])?"
    r"(?P<more>(?:[ ](?:\([^()\n]{0,30}\)|[A-Za-z][\w\-]{0,20})){0,3})"
    r"[ \t]{0,20}(?P<sep>:=|=>|[!=]?={1,2}|:(?!:|//)|%3D|\||(?=[\"']))"
    r"[ \t]{0,20}")
_OPEN_QUOTE = re.compile(r"[A-Za-z@]{0,2}(\"\"\"|'''|\\{0,8}[\"'`])")
_LEAD_MARKS = re.compile(r"[\s\-*#>$`_+({]*"
                         r"(?:(?:export|set|let|var|const|local)\s+)?[$*_`]*",
                         re.IGNORECASE)
_LEAD_WORDS = re.compile(r"[\s\-*#>$`_+]*(?:[\w'’./\-]{1,20} ){0,3}[*_`]*")
# Another field after this one, or a comment
_NEXT_FIELD = re.compile(r"[ \t]+(?:[\w.\-]{1,30}[ \t]{0,3}(?:=|:[ \t])"
                         r"|(?:#|--|//)[ \t])")
_IN_A_STRING = re.compile(r"[^;\n]{0,200};[ \t]*[\w. \-]{1,40}=")
_IN_A_FORM = re.compile(r"[^&\s]{0,200}&[\w.\-]{1,40}=")
_TAG_BEFORE = re.compile(r"<(?:[\w.\-]{1,30}:)?\Z")
_TAG_VALUE = re.compile(r"[^<>\n]{0,200}>([^<>]{1,4000})</")
_FLAG_VALUE = re.compile(r"[ \t]+[\"']?([^\s\"'\-][^\s\"']*)")
# `"name": "password", "value": "…"`, and the same in YAML, XML and HTML
_PAIRED = re.compile(r"(?:\\{0,8}[\"'])?[ \t]*,?\s{1,20}\\{0,8}[\"']?value"
                     r"\\{0,8}[\"']?[ \t]*[:=][ \t]*", re.IGNORECASE)
# "the password is FAKEpw1234", for what could not be a word
_SPOKEN = re.compile(r"[ \t]+(?:(?:is|-)[ \t]+)?`?([^\s\"'`,;|<>()=]{8,80})")
_LOGIN_PAIR = re.compile(r"[\[(]\s{0,20}\\{0,8}[\"'][^\"'\n]{0,200}[\"']\s{0,20}"
                         r",\s{0,20}\\{0,8}[\"']([^\"'\n]{1,500}?)\\{0,8}[\"']"
                         r"\s{0,20}[\])]")
_SCHEME = re.compile(
    r"(?:Bearer|Basic|Token|Digest|Api-?Key|Negotiate|NTLM|AWS4-HMAC-SHA256"
    r"|SharedAccessSignature)[ \t]+(?=\S)", re.IGNORECASE)
# The value of an Authorization header, whose first word every service makes
# up for itself: `SSWS 00ab…`, `DeepL-Auth-Key 94f8…`, `Hawk id="…", mac="…"`
_AUTH_NAMES = frozenset({"auth", "authorization", "authorisation"})
_KIND = re.compile(r"[A-Za-z][\w.\-]{0,40}[ \t]+(?=\S)")
_LISTED = re.compile(r"[\w\-]{1,40}=(?!=)")
# What follows a password in `PGPASSWORD=… psql -h live`, `export PW=…; run`
_A_COMMAND = re.compile(r"[ \t]+[a-z][\w./\-]*[ \t][^\n]{0,300}?(?<=[ \t])--?"
                        r"[A-Za-z]|[ \t]*(?:;|&&)[ \t]+[A-Za-z]")
_A_USER = re.compile(r"(?<![A-Za-z0-9])(?:user|username|user_name|uid|login|usr)"
                     r"[\"'`]?\s{0,5}[:=/]", re.IGNORECASE)
_LIST_OPENS = re.compile(r"\\?[\"']?\s{0,3}[:=]\s{0,20}\{"
                         r"|(?P<yaml>:[ \t]{0,20}\r?\n)")
_ENTRY = re.compile(r"(?P<name>[\w][\w .@\-]{0,60})\\?[\"']?[ \t]{0,9}[:=][ \t]{0,9}"
                    r"\\?[\"']?(?P<value>[^\s\"'{},\\][^\"',}\n\\]{0,300})")
_LONG_PIECE = re.compile(r"[^\s\"'`\-_./\\:+,=~]{12}")
_LONGEST = 10_000               # of one value


def _to(pattern: str, text: str, start: int, stop: int) -> int:
    match = re.compile(pattern).match(text, start, stop)
    return start if match is None else match.end()


def _closing(text: str, start: int, quote: str, stop: int) -> int:
    """Where a quoted value that began just before `start` ends, or -1."""
    stop = min(stop, start + _LONGEST)
    at = start
    while True:
        at = text.find(quote, at, stop)
        if at < 0:
            return -1
        slashes = at - len(text[start:at].rstrip("\\")) - start
        doubled = quote == "'" and at > start and text[at + 1:at + 2] == "'"
        if len(quote) == 1 and (slashes % 2 or doubled):
            at += 1 + doubled       # \" in a string, '' in SQL
            continue
        return at


def _header_key(text: str, start: int, stop: int, name: str
                ) -> Optional[tuple[int, int]]:
    """Where the key lies in the value of an `Authorization` header, behind
    the word for what kind it is."""
    if _words(name)[-1:] not in [[n] for n in _AUTH_NAMES]:
        return None
    kind = _KIND.match(text, start, stop)
    if kind is None:
        return None
    at = kind.end()
    rest = text[at:min(stop, at + _LONGEST)]
    if _LISTED.match(rest):
        said = re.findall(r"=\\?[\"']?([^\"',\s]{4,500})", rest)
        return (at, stop) if any(_looks(v) >= _MIXED for v in said) else None
    word = re.match(r"[^\s\"'`,;]*", rest).group()
    return (at, at + len(word)) if _looks(word) >= _MIXED else None


def _in_fields(text: str, strict: bool) -> list[_Found]:
    out: list[_Found] = []
    done, line, listed = 0, (0, -1), 0
    low = _lowered(text)
    for tell in _TELL.finditer(low):
        start = tell.start()
        if start < done or tell.group() in ("sig", "sid", "code=") and (
                "a" <= low[start - 1:start] <= "z"):
            continue                # design, inside, encode=
        lead = text[max(0, start - 60):start]
        begin = start - len(lead) + len(lead.rstrip(_NAME_CHARS))
        done = _NAME_REST.match(text, tell.end() - (
            tell.group() == "code=")).end()
        if start - begin >= 60:
            continue                # not a name: a picture in base64
        if begin >= line[1]:
            to = text.find("\n", start)
            line = (text.rfind("\n", 0, start) + 1,
                    to if to >= 0 else len(text))
        # A value is short, as a rule. Only for one that is a secret is it
        # worth finding out how far it goes.
        near = done + 500
        found = _field(text, begin, done, (line[0], min(near, line[1])), strict)
        if found and found[-1].end >= near:
            found = _field(text, begin, done, line, strict)
        if not found and text[done - 1:done] in "sS" and begin >= listed:
            each, listed = _in_a_list_of_them(text, begin, done)
            out += each
        out += found
        done = max([done] + [f.end for f in found])
    return out


def _in_a_list_of_them(text: str, begin: int, end: int
                       ) -> tuple[list[_Found], int]:
    """The passwords in `"passwords": {"prod": "…"}`, and in the lines under
    `passwords:`, where the name beside each is whose it is. And how far the
    list goes."""
    name, need = _each(text[begin:end])
    opened = _LIST_OPENS.match(text, end) if name else None
    if opened is None:
        return [], 0
    if opened.group("yaml") is not None:
        margin = begin - text.rfind("\n", 0, begin) - 1
        stop = _to(rf"(?:[ \t]{{{margin + 1},200}}\S[^\n]{{0,500}}(?:\n|\Z)"
                   r")+", text, opened.end(), len(text))
    else:
        stop = text.find("}", opened.end())
        stop = stop if stop >= 0 else len(text)
    out = []
    for entry in _ENTRY.finditer(text, opened.end(), stop):
        if _whose(entry.group("name")):
            out += _judged(text, *entry.span("value"), _name_says(name), name,
                           need=need)
    return out, stop


def _field(text: str, begin: int, end: int, line: tuple[int, int],
           strict: bool) -> list[_Found]:
    """The secret that the name at `begin:end` is the name of."""
    name = text[begin:end]
    prior = text[begin - 1:begin]
    if prior == "%":                # odbc_connect=UID%3Dbob%3BPWD%3D…
        name = name[2:]
    before = _WORD_BEFORE.search(text[max(0, begin - 22):begin])
    called = (before.group() if before else "") + name
    # Most of the names in a log: soon seen that nothing beside it is a key
    said = max(_name_says(called), _name_says(name))
    if said == _NO and name.lower() != "code" or (
            said == _MAYBE and not strict
            and _words(name)[-1] not in ("pass", "auth")
            and _LONG_PIECE.search(text, end, end + 200) is None):
        return []
    if prior in ("<", ":") and _TAG_BEFORE.search(
            text[max(0, begin - 32):begin]):
        tag = _TAG_VALUE.match(text, end)
        return [] if tag is None else _judged(
            text, *tag.span(1), _name_says(name), name)
    spoken = _SPOKEN.match(text, end)
    said = _name_says(called) if spoken is not None else _NO
    if said >= _LIKELY:             # "Invalid API key 9f8e…"
        found = _judged(text, spoken.start(1), spoken.start(1) + len(
            spoken.group(1).rstrip(".:!?")), said, name,
            need=_MIXED if said == _PASSWORD else _RANDOM)
        if found:
            return found
    paired = _PAIRED.match(text, end)
    after = _AFTER_NAME.match(text, end)
    if paired is not None:
        at, sep, shut, more, need = paired.end(), ":", '"', "", _MIXED
        newline = text.find("\n", at)       # it may be on the next line
        line = at, newline if newline >= 0 else len(text)
    elif name.startswith("--") and (after is None or after.group("more")
                                    or after.group("sep") not in ("=", ":")):
        flag = _FLAG_VALUE.match(text, end)
        return [] if flag is None else _judged(
            text, *flag.span(1), _name_says(name), name)
    elif after is None:
        return []
    else:
        at, need = after.end(), _NOTHING
        sep, shut = after.group("sep"), after.group("shut") or ""
        more = after.group("more").strip()
    if more and more != "is" and not more.startswith(("(", "for ")):
        called += " " + more        # "password policy", "Token Ring"
    says = _name_says(called)
    if says == _NO:
        if sep != "=" or name.lower() != "code" or prior not in ("?", "&"):
            return []
        says = _MAYBE               # ?code=… signs in to an Azure Function
    if strict:
        says = max(says, _KEY)
    if says == _MAYBE and _words(name)[-1] == "pass" and _A_USER.search(
            text, max(0, begin - 120), at + 120):
        says = _PASSWORD
    line_from, line_to = line
    if name.startswith(".") and sep == ":":
        return []                   # a style sheet's .password:hover
    if sep == "|":
        if text[line_from:begin].strip(" \t*`") not in ("", "|"):
            return []
        need = _MIXED if says >= _KEY else _RANDOM
        return _judged(text, at, _to(r"[^|\n]*", text, at, line_to), says,
                       name, need=need)
    if not sep and (shut or more or text[end:end + 1] in "\"'"):
        return []
    if not sep and not name.isupper():
        need = _MIXED               # the password 'x', as opposed to PASSWORD
    if prior and prior in "*`_" and not shut:
        at = _to(r"[*`_]{0,3}[ \t]{0,9}", text, at, line_to)

    if text[at:at + 1] in ("[", "(") and _words(name)[-1] in (
            "auth", "login", "creds", "credentials"):
        pair = _LOGIN_PAIR.match(text, at)
        return [] if pair is None else _judged(
            text, *pair.span(1), _PASSWORD, name, need=_MIXED)
    if sep == "=>":                 # {'password' => 'x'} in PHP or Ruby, but
        need = _MIXED               # "password" => red, bold is a rule
    opening = _OPEN_QUOTE.match(text, at)
    if opening is not None:
        quote = opening.group(1)
        closed = _closing(text, opening.end(), quote,
                          len(text) if len(quote) == 3 else line_to)
        if closed >= 0:
            return _judged(text, opening.end(), closed, says, name, need=need)
    if sep == "=>":
        if text[end:at] != sep:
            return []
        sep, at = "=", at - 1       # DB_PASSWORD=>k2…, or Secret=>red
    if re.search(r"[\"']", shut) and "]" not in shut:       # {"token": 12345}
        stop = _to(r"[^\s,}\]>]*", text, at, line_to)
        return [] if text[at:at + 1] in ("{", "[", "(") \
            or text[at:stop].isalpha() else _judged(
                text, at, stop, says, name, False, need)

    inside = prior in ("'", '"')
    if inside:                      # curl -H 'X-API-Key: abc'
        shut_at = text.find(prior, at, line_to)
        line_to = shut_at if shut_at >= 0 else line_to
        line_from = begin
    if "cookie" in name.lower() and sep == ":" and re.match(
            r"[\w.\-]{1,80}=", text[at:at + 81]):
        return _pieces(text, at, line_to)
    key = _header_key(text, at, line_to, name)
    if key is not None:
        return _pieces(text, *key, not re.search(
            r"[\s()\[\]{}]", text[key[0]:key[1]]))
    scheme = _SCHEME.match(text, at, line_to)
    if scheme is not None:
        at = scheme.end()
        if "auth" in name.lower():
            says = _PASSWORD
    beside = text[max(line_from, begin - 3):begin].rstrip(" \t")[-1:]
    lead = text[max(line_from, begin - 90):begin]
    in_braces = sep == "=" and text[at:at + 1] == "{"
    if beside in ("?", "&") or sep == "=" and _IN_A_FORM.match(
            text, at, line_to) and not (in_braces and beside == ";"):
        stop = _to(r"[^&\s\"'<>#)]*", text, at, line_to)
        says += says in (_LIKELY, _KEY)
    elif sep == "%3D":
        stop = _to(r"(?:(?!%3B|%26)[^\s&;\"'])*", text, at, line_to)
    elif in_braces and (beside == ";" or text[at:line_to].find("}") > 0):
        stop = _to(r"\{[^}\n]{0,200}\}?", text, at, line_to)    # Pwd={a;b}
        if not _stand_in(text[at:stop]) and _verdict(
                says, text[at:stop].strip("{}"))[0]:
            return _pieces(text, at, stop)
        return []
    elif sep == "=" and (beside == ";"
                         or _IN_A_STRING.match(text, at, line_to)):
        stop = _to(r"[^;\n\"']*", text, at, line_to)
    elif sep in ("=", ":", ":=") and (
            _LEAD_MARKS if sep == "=" else _LEAD_WORDS).fullmatch(lead):
        stop = min(line_to, at + _LONGEST)
        following = _NEXT_FIELD.search(text, at, min(stop, at + 400))
        stop = following.start() if following else stop
        if following and text[stop - 1:stop] == ",":
            stop -= 1               # Secret=red, Public=green
        if sep == "=" and text[end:at] == "=" and name.isupper():
            word = _to(r"[^\s;]*", text, at, stop)
            if _A_COMMAND.match(text, word, line_to):
                stop = word
        stop -= len(re.search(r"(?: (?:and|or)|;)?\Z", text[at:stop],
                              re.IGNORECASE).group())
    else:
        stop = _to(r"(?:[$%]\{[^}\n]{0,200}\}|[^\s\"'`,;)}\]|<])*"
                   if sep == ":" else
                   r"[^\s\"'`&;|<]*", text, at, line_to)
        while stop > at and text[stop - 1] in ",)":
            stop -= 1
        if re.match(r"[ \t]+[A-Za-z]", text[stop:stop + 9]) \
                and not _NEXT_FIELD.match(text, stop):
            need = max(need, _MIXED)        # "...the password: then press OK"
    # no variable has a dash in its name, so this is a header and not code
    return _judged(text, at, stop, says, name, "-" in name, need)


# What stands beside a password. Beside anything else, `"password": "IT desk"`
# is one line of a table of words.
_SETTINGS = _LOGINS | _ABOUT | frozenset("""
    client account warehouse schema bucket driver dsn instance grant ssl
    sslmode encrypt trusted trust persist initial catalog connection connect
    protocol workspace organisation organization org company cluster catalogue
    who person owner team""".split())
_WORDS_ONLY = re.compile(r"[A-Za-z][A-Za-z &'\-]{0,60}")
_A_LINE_OF_IT = re.compile(
    r"[\"']?([A-Za-z][\w &/.\-]{0,40})[\"']?\s{0,9}[:=]\s{0,9}"
    r"[\"']?([A-Za-z#][\w &'/\-]{0,60}?)[\"']?\s{0,9}(?=[,;}\n]|\Z)")


def _a_category(text: str, start: int, stop: int) -> bool:
    """Whether a word that goes by the name of a password is one of a table of
    words: `{"password": "IT support", "printer": "Facilities"}`."""
    if not _WORDS_ONLY.fullmatch(text, start, stop):
        return False
    since = max(0, start - 400)
    lead, rest = text[since:start], text[stop:stop + 400]
    opened = max(lead.rfind("{"), lead.rfind("}"))
    if opened >= 0 and lead[opened] == "{":
        rest = rest[:rest.find("}") + 1 or None]
        lead = lead[opened + 1:]
    else:
        lead, rest = lead[lead.rfind("\n") + 1:], rest.split("\n")[0]
    # this one's own name is at the end of `lead`
    others = _A_LINE_OF_IT.findall(lead) + _A_LINE_OF_IT.findall(
        rest.lstrip("\"' ").lstrip(",; "))
    return bool(others) and all(
        _name_says(name) == _NO and _SETTINGS.isdisjoint(_words(name))
        for name, _word in others)


def _judged(text: str, start: int, stop: int, says: int, name: str,
            quoted: bool = True, need: int = _NOTHING) -> list[_Found]:
    """The value between two points, if it is a secret; or the first word of
    it, in "FAKEkey26 (ask Sam)". That word is what to look for elsewhere,
    when all of a line is masked: "password: FAKEpw26, but it fails"."""
    if quoted:
        key = _header_key(text, start, stop, name)
        if key is not None:
            return _pieces(text, *key, not re.search(
                r"[\s()\[\]{}]", text[key[0]:key[1]]))
        scheme = _SCHEME.match(text, start, stop)
        if scheme is not None:
            start = scheme.end()
            if "auth" in name.lower():
                says = _PASSWORD
    value = text[start:stop]
    said = value.strip().lower().rstrip(")")
    if said in (name.lower().strip("-"), "pw", "pwd", "passwd") \
            or not quoted and "_" in said and _IDENTIFIER.fullmatch(said) \
            and _name_says(said) >= _KEY \
            or name.lower() + " " in said and _WORDS_ONLY.fullmatch(said):
        return []       # password=db_password, {"password": "Password reset"}
    secret, seek = _verdict(says, value, quoted, need, name)
    if secret and says >= _SECRET and _a_category(text, start, stop):
        return []
    found = _pieces(text, start, stop, seek) if secret else []
    first = re.match(r"[^\s,;]*", value[:500])
    if not seek and first.end() < len(value.rstrip()):
        word = first.group().rstrip(".)")
        secret, seek = _verdict(says, word, quoted, max(
            need, _MIXED if says >= _KEY else _RANDOM), name)
        if seek or secret and not found:
            found = _pieces(text, start, start + len(word), seek) + found
    return found


# -- a shape

_SHAPES = re.compile(r"""
    \b(?P<how>Bearer|Basic)[ \t]+(?P<scheme>[A-Za-z0-9._~+/=\-]{8,})
  | (?<![A-Za-z0-9])(?P<key>
        sk-(?=[a-z\-]{0,20}[A-Z0-9])[\w\-]{16,} | [sr]k_(?:live|test)_\w{10,}
      | gh[pousr]_[A-Za-z0-9]{20,} | github_pat_\w{20,} | glpat-[\w\-]{16,}
      | xox[a-z]-[\w\-]{10,} | (?:AKIA|ASIA)[0-9A-Z]{16} | AIza[\w\-]{30,}
      | hf_[A-Za-z0-9]{20,} | pypi-[\w\-]{30,} | npm_[A-Za-z0-9]{30,}
      | SG\.[\w\-]{16,}\.[\w\-]{16,} | dapi[0-9a-f]{30,} | ya29\.[\w\-]{20,}
      | dop_v1_[0-9a-f]{30,} | shp(?:at|ca|pa|ss)_[0-9a-fA-F]{30,}
      | eyJ[\w\-]{8,2000}+\.[\w\-]{8,}(?:\.[\w\-]*|\Z))
  | (?:hooks\.slack\.com/(?:services|workflows|triggers)
      | discord(?:app)?\.com/api/webhooks
      | webhook\.office\.com/webhookb2)/(?P<hook>[^\s"'<>]+)
  | api\.telegram\.org/bot(?P<bot>[^/\s"']+)
  | (?<!\S)(?:-u|--user)[ \t=]+["']?[^\s:"']{1,200}:(?P<curl>[^\s"']+)
  | (?P<by>(?i:identified[ ]by))[ ](?i:password[ ])?["'](?P<sql>[^'"\n]+)["']
  | -----BEGIN[ ][A-Z ]{0,40}PRIVATE[ ]KEY-----(?P<pem>.*?)(?:-----END|\Z)
""", re.VERBOSE | re.DOTALL)
_WHOSE_LOGIN = re.compile(r"\b(?:user|role|login)\b", re.IGNORECASE)


def _in_shapes(text: str) -> list[_Found]:
    out: list[_Found] = []
    done = 0
    for hint in _SHAPE_HINT.finditer(_lowered(text)):
        match = _SHAPES.match(text, hint.start()) \
            if hint.start() >= done else None
        if match is None:
            continue
        kind, done = match.lastgroup, match.end()
        value = match.group(kind)
        if kind == "scheme" and _looks(value) < (
                _RANDOM if match.group("how") == "Basic" else _MIXED):
            continue                # "Basic authentication"
        if kind == "curl" and value.isdigit():
            continue                # docker run -u 1000:1000
        if kind == "sql" and not match.group("by").isupper() \
                and not _WHOSE_LOGIN.search(
                    text, max(0, match.start() - 120), match.start()):
            continue                # rows identified by 'customer_id'
        out += _pieces(text, *match.span(kind), kind != "pem"
                       and not _everyday(value))
    return out


def _in_text(text: str, strict: bool = False) -> list[_Found]:
    return _in_addresses(text) + _in_fields(text, strict) + _in_shapes(text)


# ------------------------------------------------------- code that gives it away

_TOKEN = re.compile(r"""
    (?P<comment>\#[^\n]*)
  | (?P<prefix>[rbuft]{0,2})(?P<quote>\"\"\"|'''|"|')
  | (?P<word>[^\W\d]\w*) | (?P<number>\d[\w.]*)
  | (?P<op>[=!<>:]=|\\\r?\n|[^\w \t\r])
""", re.VERBOSE | re.IGNORECASE)
_LITERAL_ENDS = {
    '"': re.compile(r'(?:[^"\\\n]|\\.)*+', re.DOTALL),
    "'": re.compile(r"(?:[^'\\\n]|\\.)*+", re.DOTALL),
    '"""': re.compile(r'(?:[^"\\]|\\.|"(?!""))*+', re.DOTALL),
    "'''": re.compile(r"(?:[^'\\]|\\.|'(?!''))*+", re.DOTALL)}
_FORMATTED = re.compile(r"\\.|\{\{|\}\}|[{}\n]|\"\"\"|'''|[\"']", re.DOTALL)


def _whole_statements() -> "re.Pattern":
    """Statements that end where their line does, brackets, strings and all.
    Only the ones with a telling word in them are read closely, and running
    over the others like this is what makes a long script quick."""
    string = (r'"""(?:[^"\\]|\\.|"(?!""))*+"""|"(?!"")(?:[^"\\\n]|\\.)*+"'
              r"|'''(?:[^'\\]|\\.|'(?!''))*+'''|'(?!'')(?:[^'\\\n]|\\.)*+'"
              r"|\"\"(?!\")|''(?!')|\#[^\n]*+")
    inside = rf"(?:[^()\[\]{{}}\"'#]|{string})*+"
    for _ in range(3):
        inside = (rf"(?:[^()\[\]{{}}\"'#]|{string}|\({inside}\)"
                  rf"|\[{inside}\]|\{{{inside}\}})*+")
    return re.compile(rf"(?:(?:[^()\[\]{{}}\"'#\\\n]|{string}|\({inside}\)"
                      rf"|\[{inside}\]|\{{{inside}\}})*+\n)*+", re.DOTALL)


_WHOLE_STATEMENTS = _whole_statements()
_COMPOUND = frozenset({"if", "elif", "else", "for", "while", "with", "def",
                       "class", "try", "except", "finally", "case", "match",
                       "async"})
_KEYWORDS = frozenset({"and", "or", "if", "else", "in", "not", "is", "return",
                       "yield", "assert", "lambda", "raise", "await"})
# Which argument of a call is the password, counting from 0; -1 for a call
# that is given nothing else.
_PASSWORD_ARGUMENT = {
    "login": 1, "HTTPBasicAuth": 1, "BasicAuth": 1, "HTTPDigestAuth": 1,
    "HTTPProxyAuth": 1, "HttpNtlmAuth": 1, "UserCredential": 1,
    "ClientCredential": 1, "with_user_credentials": 1,
    "with_client_credentials": 1, "ClientSecretCredential": 2,
    "UsernamePasswordCredential": 2, "add_password": 3, "set_password": -1,
    "setpassword": -1, "decrypt": -1, "SecretStr": -1,
    "AzureKeyCredential": -1}
# Calls that hand back what they were given...
_WRAPS = frozenset({"quote", "quote_plus", "SecretStr", "Secret", "str",
                    "bytes", "b64encode", "escape"})
# ...and those that take a name and its value
_NAMES_A_VALUE = frozenset({
    "get", "getenv", "pop", "setdefault", "option", "config", "set",
    "add_header", "putheader", "setenv", "putenv"})
_A_FILE_NAME = re.compile(r"\.(?:pdf|csv|tsv|txt|json|xlsx?|docx?|pptx?|zip|7z"
                          r"|gpg|pgp|enc|bin|dat|parquet)\Z", re.IGNORECASE)
_LONGEST_STATEMENT = 100_000
_PAIR_NAMES = frozenset({"auth", "login", "creds", "credentials"})


class _Frame:
    """What is known inside one pair of brackets, or in one statement."""
    __slots__ = ("bracket", "call", "outer", "name", "compared", "annotated",
                 "last", "literal", "before", "targets", "commas", "pair",
                 "compound")

    def __init__(self, bracket: str = "", call: str = "",
                 outer: tuple = ("", _NOTHING)) -> None:
        self.bracket, self.call = bracket, call
        self.outer = outer          # what the whole of it goes by
        self.name = ""              # what the next value in it goes by...
        self.compared = ""          # ...and only the next: `token == "…"`
        self.annotated = ""         # the name in `token: str = "…"`
        self.last = ""              # the last word, or the name in `["Name"]`
        self.literal: Optional[str] = None      # the string before this
        self.before: list[str] = []     # `user, password` of `… = "bob", "…"`
        self.targets: list[str] = []
        self.commas = 0
        self.pair = ""              # the "name" of {"name": …, "value": …}
        self.compound = False       # `if`, `def`: a `:` begins a statement

    def names(self) -> tuple[str, int]:
        """`(name, how much more than its name it needs)` for the value that
        comes next."""
        if self.bracket == "{" and self.name and _whose(self.name) \
                and (each := _each(self.outer[0]))[0]:
            return each
        if self.compared or self.name:
            return self.compared or self.name, _NOTHING
        if len(self.targets) > 1:
            return self.targets[min(self.commas, len(self.targets) - 1)], \
                _NOTHING
        if self.targets:
            return self.targets[0], _MIXED if self.commas else _NOTHING
        if self.call:
            if self.literal is not None:
                return self.literal, _NOTHING \
                    if self.call in _NAMES_A_VALUE else _MIXED
            if self.call in _NAMES_A_VALUE and not self.commas:
                return "", _NOTHING             # get("API_KEY") names one
            # what a call is given is seldom what it hands back
            return self.outer[0], self.outer[1] if self.call in _WRAPS \
                else _RANDOM
        if self.bracket == "[":
            if (self.literal or "").startswith("-"):
                return self.literal or "", _NOTHING     # ["--password", "…"]
            return self.outer[0], max(self.outer[1], _MIXED)
        return self.outer if self.bracket == "(" else ("", _NOTHING)


def _literal(source: str, start: int, quote: str, formatted: bool
             ) -> tuple[int, list[tuple[int, int]]]:
    """Where the inside of a string ends, and where each `{…}` of an f-string
    lies in it."""
    if not formatted:
        return _LITERAL_ENDS[quote].match(source, start).end(), []
    fields: list[tuple[int, int]] = []
    depth, opened, inner = 0, 0, ""
    for part in _FORMATTED.finditer(source, start):
        what = part.group()
        if inner:                   # a string inside a `{…}`
            if what == inner:
                inner = ""
        elif what[0] in "\"'":
            if depth:
                inner = what
            elif what.startswith(quote):
                return part.start(), fields
        elif what == "\n":
            if len(quote) == 1:
                return part.start(), fields
        elif what[0] == "{" and (depth or what == "{"):
            opened = opened if depth else part.start()
            depth += len(what)
        elif what[0] == "}" and depth:
            depth -= len(what)
            if depth <= 0:
                fields.append((opened, part.end() + depth))
                depth = 0
    return len(source), fields


def _in_code(source: str) -> list[_Found]:
    """The secrets written into Python, in its strings and comments only: the
    code around them (`password=password`) is not a secret and has to stay
    readable. Read loosely, so that half-written code will do too."""
    out: list[_Found] = []
    frames = [_Frame()]
    hints = _HINT.finditer(_lowered(source))
    hint = next(hints, None)
    at, since, fresh = 0, 0, True       # fresh: a statement begins here
    while True:
        if fresh and not frames[-1].bracket:
            while hint is not None and hint.start() < at:
                hint = next(hints, None)
            if hint is None:
                return out
            start = _WHOLE_STATEMENTS.match(source, at, source.rfind(
                "\n", at, hint.start()) + 1 or at).end()
            since += start - at
            at = start
        elif at - since > _LONGEST_STATEMENT:       # not Python, or data
            return out + _shifted(_in_text(source[at:]), at)
        token = _TOKEN.search(source, at)
        if token is None:
            return out
        at, kind = token.end(), token.lastgroup
        frame, what = frames[-1], token.group()
        first, fresh = fresh, False
        if kind == "word":
            if first:
                frame.compound = what in _COMPOUND
            frame.literal = None
            frame.last = "" if what in _KEYWORDS else what
            if not frame.last:
                frame.compared = ""
        elif kind == "quote":
            quote = token.group("quote")
            end, fields = _literal(source, at, quote, "f" in what.lower())
            content = _in_literal(source, at, end, fields, frame,
                                  source[end + len(quote):][:1], out)
            frame.literal, frame.last, frame.compared = content, "", ""
            at = end + len(quote)
            since += end - token.start()        # however long a string is
        elif kind == "comment":
            fresh = first
            out += _shifted(_in_text(what), token.start())
        elif kind == "number":
            frame.last, frame.literal, frame.compared = "", None, ""
        elif what[0] == "\\":
            fresh = first
        elif what == "\n" or (what == ";" and not frame.bracket):
            if not frame.bracket:
                frames[-1], fresh = _Frame(), True
                since = at if what == "\n" else since
        elif what in "([{":
            follows = bool(frame.last) or frame.literal is not None
            frames.append(
                _Frame("index") if what == "[" and follows else
                _Frame(what, frame.last if what == "(" else "", frame.names()))
            if not follows and what != "{" and not frame.commas \
                    and len(frame.targets) > 1:     # user, password = ("bob",
                frames[-1].targets = frame.targets
            frame.compared = ""
        elif what in ")]}":
            if len(frames) > 1:
                closed, frame = frames.pop(), frames[-1]
                if closed.bracket == "index" and closed.literal is not None:
                    frame.last = closed.literal
                frame.last = frame.last or ")"
                frame.literal = None
        elif what in ("=", ":="):
            name = frame.annotated or frame.last
            if frame.bracket:
                frame.name = name
            else:
                frame.targets = frame.before + [name]
                frame.before, frame.commas = [], 0
            frame.annotated, frame.last, frame.literal = "", "", None
        elif what in ("==", "!="):
            frame.compared = frame.last
            frame.last, frame.literal = "", None
        elif what == ":" and frame.compound and not frame.bracket:
            frames[-1], fresh = _Frame(), True
        elif what == ":":
            if frame.bracket == "{":
                frame.name = frame.last if frame.literal is None \
                    else frame.literal
            else:
                frame.annotated = frame.last
            frame.last, frame.literal = "", None
        elif what == ",":
            if not frame.bracket and not frame.targets:
                frame.before.append(frame.last)
            if frame.name or not (frame.call or frame.bracket == "["):
                frame.literal = None        # it named nothing
            frame.commas += 1
            frame.name = frame.annotated = frame.last = frame.compared = ""
        else:
            frame.last, frame.literal = "", None


def _shifted(found: list[_Found], by: int) -> list[_Found]:
    return [f._replace(start=f.start + by, end=f.end + by) for f in found]


def _in_literal(source: str, start: int, end: int,
                fields: list[tuple[int, int]], frame: _Frame, follows: str,
                out: list[_Found]) -> str:
    """Add the secrets in one string to `out`; the string."""
    content = source[start:end]
    for a, b in fields:
        inner = source[a + 1:b - 1]
        if "'" in inner or '"' in inner:
            out += _shifted(_in_code(inner), a + 1)
        content = content[:a - start] + _CODE_IN_TEXT * (b - a) \
            + content[b - start:]
    if not content:
        return content
    name, need = frame.names()
    if frame.name == "name" or not frame.commas and not frame.name and (
            frame.call in _NAMES_A_VALUE
            or not frame.call and frame.bracket in ("(", "[")):
        frame.pair = content
    elif frame.pair and _name_says(frame.pair) != _NO and (
            frame.name in ("value", "default") or not frame.name
            and not frame.call and frame.commas == 1 and follows in ")]"
            and len(frame.targets) < 2):
        name, need = frame.pair, _MIXED     # ("password", "…")
    says = _name_says(name) if name else _NO
    if frame.literal is not None and (
            frame.name or not (frame.call or frame.bracket == "[")):
        need = _MIXED               # "the rest " "of a sentence"
    if frame.commas == 1 and not frame.name and not frame.call \
            and frame.bracket in ("", "(", "[") and len(frame.targets) < 2:
        # auth=("bob", "…"), creds = "bob", "…"
        last = (_words(name) or [""])[-1]
        if last in _PAIR_NAMES:
            says = _PASSWORD
            need = _NOTHING if last == "auth" and frame.bracket == "(" \
                else _MIXED
    if frame.call and not frame.name:
        which = _PASSWORD_ARGUMENT.get(frame.call)
        if frame.call == "decrypt" and _A_FILE_NAME.search(content):
            return content
        if which == frame.commas or (
                which == -1 and not frame.commas and follows == ")"):
            says, need = _PASSWORD, _NOTHING
    if says == _MAYBE and _words(name)[-1] == "pass" and _A_USER.search(
            source, max(0, start - 120), end + 120):
        says = _PASSWORD
    if frame.bracket == "[" and frame.literal in ("-u", "--user") \
            and ":" in content:             # ["curl", "-u", "bob:…"]
        skip = content.index(":") + 1
        out += _shifted(_pieces(content, skip, len(content)), start)
        return content
    if frame.bracket == "{" and "cookies" in _words(frame.outer[0]):
        says = max(says, _KEY)
    if frame.call in _NAMES_A_VALUE and _SPACE.search(content):
        need = _MIXED               # labels.get("password", "None set")
    if says != _NO:
        found = _judged(content, 0, len(content), says, name, need=need)
        if found and says >= _SECRET and _a_category(source, start, end):
            return content
        if found:
            out += _shifted(found, start)
            return content
    if _HINT.search(_lowered(content)):
        out += _shifted(_in_text(content), start)
    return content


# ------------------------------------------------------------------- the masks

class _Numbers:
    """Which number each secret goes by, for as long as the app is open.

    The number is what lets a password be put back: with every mark the same,
    which of two a model had meant could only be guessed from the lines around
    it. A chat ends with the app, so no mark outlives its number.
    """

    def __init__(self) -> None:
        self._numbers: dict[str, int] = {}
        self._values: list[str] = []
        self._lock = threading.Lock()

    def of(self, value: str) -> int:
        with self._lock:
            number = self._numbers.get(value)
            if number is None:
                self._values.append(value)
                number = self._numbers[value] = len(self._values)
            return number

    def value(self, number: int) -> Optional[str]:
        with self._lock:
            return self._values[number - 1] \
                if 0 < number <= len(self._values) else None


_numbers = _Numbers()


def mark(value: str) -> str:
    """What stands for this secret wherever it is masked: `<hidden 3>`."""
    return f"<hidden {_numbers.of(value)}>"


def count_marks(text: str) -> int:
    return len(MARK.findall(text))


def around_marks(text: str, change) -> str:
    """`text` with `change` made to each piece of it that is not a mark."""
    out, at = [], 0
    for found in MARK.finditer(text):
        out += [change(text[at:found.start()]), found.group()]
        at = found.end()
    return "".join(out + [change(text[at:])])


def _search(text: str, code: bool, strict: bool) -> tuple:
    if not _HINT.search(_lowered(text)):
        return ()
    found = _in_code(text) if code else _in_text(text, strict)
    return tuple(sorted(found, key=lambda f: (f.start, f.end)))


_search_cached = lru_cache(maxsize=8192)(_search)


class _LongOnes:
    """What was found in the long texts asked about lately, up to so many
    characters of them. Not up to so many texts: a flow asks about all of its
    scripts in turn, and with room for one fewer none would ever be there."""

    _ROOM = 40_000_000

    def __init__(self) -> None:
        self._held: dict[tuple, tuple] = {}
        self._size = 0
        self._lock = threading.Lock()

    def __call__(self, *asked) -> tuple:
        with self._lock:
            found = self._held.pop(asked, None)
            if found is not None:
                self._held[asked] = found       # the latest is the last
                return found
        found = _search(*asked)
        with self._lock:
            if asked not in self._held:
                self._held[asked] = found
                self._size += len(asked[0])
            while self._size > self._ROOM:
                oldest = next(iter(self._held))
                del self._held[oldest]
                self._size -= len(oldest[0])
        return found


_search_long = _LongOnes()


def _find(text: str, code: bool = False, strict: bool = False) -> tuple:
    """Every secret `text` holds by its place or its shape, in order. The same
    settings are asked about over and over in a chat, so they are remembered."""
    look = _search_cached if len(text) <= 20_000 else _search_long
    return look(text, code, strict)


def _spans(text: str, known: Iterable[str], code: bool, strict: bool
           ) -> list[tuple[int, int]]:
    """Where the masks go, in order. Two that overlap are one."""
    found = _find(text, code, strict)
    spans = [(f.start, f.end) for f in found]
    # One that is recognised where it is typed may well stand a second time in
    # the same text, where nothing says what it is.
    again = {value for f in found if f.seek
             and len(value := text[f.start:f.end].strip()) >= SHORTEST}
    if len(again) * len(text) > 300_000_000:
        again = ()
    for value in {*known, *again}:
        at = text.find(value) if value else -1
        while at >= 0:
            spans.append((at, at + len(value)))
            at = text.find(value, at + len(value))
    out: list[tuple[int, int]] = []
    for start, end in sorted(spans):
        if out and start < out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], end))
        else:
            out.append((start, end))
    return out


def _in_other_words(value: str) -> set[str]:
    """A secret as it is, as JSON has it and as an address does."""
    raw = value.encode("utf-8", "surrogatepass")
    coded = {quote(raw), quote(raw, safe=""), quote_plus(raw)}
    return {value, json.dumps(value)[1:-1],
            json.dumps(value, ensure_ascii=False)[1:-1], *coded,
            *(re.sub("%..", lambda two: two[0].lower(), one) for one in coded)}


def spelt(known: Iterable[str]) -> frozenset[str]:
    """These secrets as a message may have them: as they are, on one line, a
    line at a time, as Python writes them in a list or an error, in JSON and
    in an address."""
    return frozenset(way for value in known for way in (
        *_in_other_words(value), " ".join(value.split()),
        value.replace("\n", " "), repr(value)[1:-1],
        *(line for line in re.split(r"[\r\n]+|\\[rn]", value)
          if len(line) >= _BEGUN)) if way)


#: How much of the beginning of a secret is taken for one: before the "…" of
#: a text that was cut short, and anywhere else. (Less, and a password like
#: London2024! would hide London.)
_CUT, _BEGUN = 4, 2 * SHORTEST


def hide_cut(text: str, known: Iterable[str], least: int = _CUT) -> str:
    """`hide`, for a text in which one of the `known` may be cut short.
    `least` is how much of one before the "…" is taken for it."""
    known, pieces = set(known), set()
    if "…" in text:
        for size in range(_CUT - 1, least - 1, -1):
            for value in {v[:size]: v for v in known if len(v) > size}.values():
                text = re.sub(rf"(?<![^\W_]){re.escape(value[:size])}(?=…)",
                              mark(value), text)
    for value in known:
        at = text.find(value[:_CUT])
        while at >= 0:
            size = len(os.path.commonprefix(
                [value, text[at:at + len(value)]]))
            if size >= _BEGUN or size >= _CUT and text.startswith(
                    ("…", "..."), at + size):
                pieces.add(text[at:at + size])
            at = text.find(value[:_CUT], at + 1)
    return hide(text, known | pieces)


def _put_in(held: str, values: list[str]) -> str:
    parts = held.split(_HELD)
    return "".join(a + b for a, b in zip(parts, [*values, ""]))


def hide(text: str, known: Iterable[str] = (), *, code: bool = False,
         strict: bool = False) -> str:
    """`text` with each secret in it replaced by its mark, `<hidden 3>`.

    `known` are values to replace wherever they stand. `code` reads it as
    Python, and `strict` as HTTP headers, where any `…key` is a key.
    """
    if not text:
        return text
    text = text.replace(_HELD, "\ufffd")
    held = MARK.sub(_HELD, text)
    out, at = [], 0
    for start, end in _spans(held, known, code, strict):
        # a mark that is there already stays the one it is
        out += [held[at:start], *(mark(piece) if piece not in ("", _HELD)
                                  else piece for piece in
                                  re.split(f"({_HELD})", held[start:end]))]
        at = end
    return _put_in("".join(out + [held[at:]]), MARK.findall(text)) \
        if out else text


# -------------------------------------------------------- and what they stood for

_FAR = 60                       # lines: as far as a block of text is followed
_WIDE = 4000                    # characters: as far as a statement is
_HEADING = re.compile(r"\[[^\[\]]+\]|#+ .*")
# What a secret belongs to, when it is named beside it: a server...
_VALUE_THERE = (r"[\"`]?\]?\s{0,9}(?:=|:(?!//)|%3D)\s{0,9}[\[(]?\"?"
                r"((?:[^\",;&|(){}\[\]\s]|,(?=\d))*)")
_SERVER = re.compile(
    r"(?<![A-Za-z0-9])(?:servers?|hosts?|hostname|host name|hostaddr|site"
    r"|data source|network address|addr|address|ur[li]|base|base_url|endpoint"
    r"|domain|account|account_?name|dsn|dbq|service|service_?name|instance"
    r"|instance_?name|proxy|machine|tenant|tenant_?id"
    r"|failover_?partner)" + _VALUE_THERE
    + r"|(?<!\S)(?:-h|-S|--host)[ =]([^\s\"]+)", re.IGNORECASE)
_IN_ADDRESS = re.compile(r"[A-Za-z][\w+.\-]{0,30}://([^/?#\s\"`]*)")
_LIKE_A_HOST = re.compile(
    r"(?<=\")(?:(?:[A-Za-z0-9][\w\-]{0,60}\.){1,8}[A-Za-z][\w\-]{1,20}(?::\d+)?"
    r"|\d{1,3}(?:\.\d{1,3}){3}(?::\d+)?|[\w\-]{1,60}:\d{2,5}|localhost)"
    r"(?:/[^\s\"]*)?(?=\")")
_ELSEWHERE = re.compile(r"[?&;]((?:host|hostaddr|server|port|user)=[^&;]*)",
                        re.IGNORECASE)
_WITH_PORT = re.compile(r"([^/]*?)[:,](\d{1,5})(/.*)?")
_PORT = re.compile(r"(?<![A-Za-z0-9])port\"?\s{0,9}[=:]\s{0,9}\"?(\d{1,5})",
                   re.IGNORECASE)
# ...and a user
_LOGIN_NAME = re.compile(
    r"(?<![A-Za-z0-9])(?:users?|uid|user_?name|user id|login|usr|email"
    r"|logon_?id|client_?id)" + _VALUE_THERE
    + r"|(?<!\S)(?:-u|-U)[ =]([^\s\":]+)", re.IGNORECASE)
# Parts that may be changed beside a password: it is as safe there as before
_HARMLESS = re.compile(
    r"(?<![A-Za-z0-9])(?:database|dbname|db|initial catalog|catalog|schema"
    r"|(?:odbc )?driver|sslmode|encrypt|trustservercertificate|charset"
    r"|(?:\w{1,20}[_ ])?timeout|application_?name|app|autocommit|scope"
    r"|grant_type|version|warehouse|port|accept|content-type)"
    r"\"?\s{0,9}[=:]\s{0,9}(?:\{[^}\n]*\}|\"[^\"\n]*\"|[^\",;&)}\]\s]*)",
    re.IGNORECASE)
_A_WORD = re.compile(r"[^\s\"`,;=(){}\[\]:|<>&*]+")
# Beside a server that is named, only what is given with no name of its own
# may be another one: `get(LIVE + "/a", proxy="…")`. Not an address, which has
# been looked at, what is called, or what the result goes by.
_SAID_BY_NAME = re.compile(
    r"[A-Za-z][\w+.\-]{0,30}://[^\s\"]*|[\w.]{1,80}(?=\()"
    r"|[\w.\-]{1,80}\"?\s{0,9}(?:=(?!=)|:)\s{0,9}"
    r"(?:\"[^\"\n]*\"|[^\s\",;&(){}\[\]]*)")
_NAMED = re.compile(
    r"([\w.\-]{1,60})(?:\\{0,8}[\"'`*]{1,3}\]?|\])?[ \t]{0,9}"
    r"(?:(?::=|=>|[!=]?={1,2}|:|%3D)[ \t]{0,9}|(?=[\"']))[*`]{0,3}[ \t]{0,3}"
    r"(?:[\w.]{0,40}\(|\\{0,8}[\"'({\[]|[A-Za-z]{1,2}(?=[\"'])"
    r"|[A-Za-z][\w\-]{1,40}[ ])*\Z", re.IGNORECASE)
_FIELD = re.compile(r"([\w.\-\[\]\"]{1,80}?)\"?\s{0,3}[:=]\s{0,3}"
                    r"(?:\"[^\"\n]*\"|[^\s,;&]+)")
_FLAGGED = re.compile(r"(?:\A|\s)(--?[\w\-]+[ =][\"']?(?:[^\s:\"']*:)?)\Z")
# A line that begins a block, or says what the block is called
_BEGINS = re.compile(
    r"\[[^\[\]]+\]|(?:#|--|//).*|(?!(?:import|from|return)\b).*[:({\[]"
    r"|(?:- )?[\"']?(?:name|id|key|env|environment|stage|profile|label|title"
    r"|alias)[\"']?\s*[:=].*", re.IGNORECASE)
_LITERAL_BEGINS = re.compile(r"[A-Za-z]{0,2}(?:\"\"\"|\x27\x27\x27|[\"'])")


# A piece of a mark, or one in a spelling nobody thought of
_LIKE_A_MARK = re.compile(
    r"[<\[({\u2039\uff1c;]\s{0,3}/?hidden\b[^\n]{0,20}|\bhidden[\W_]{0,3}\d+"
    r"|</hidden", re.IGNORECASE)
# What reads the braces or the percent signs in the string before it
_FILLS_IN = re.compile(r"[\"'][ \t]*(?:%(?!=)|\.format(?:_map)?\()")


def put_back(proposed: str, current: str, shown: str) -> Optional[str]:
    """What a model wrote, with each mark in it replaced by the secret it
    stands for, or None when a secret may not stand there.

    `current` is the text as it is stored and `shown` is how the model saw it:
    `hide(current)`, with the names of hidden columns perhaps replaced too.

    A mark says by its number which secret it is, so moving two about cannot
    mix them up. What is refused is a secret that is not in `current`, one
    that would stand in more places than it did, and one that something else
    would now be done with: another name, server or user beside it. Otherwise
    a request to "use the same password for this other server" would hand it
    over.
    """
    if proposed == shown:
        return current
    theirs = {m.group() for m in _MARK_LIKE.finditer(current)}
    text = _MARK_LIKE.sub(
        lambda m: m.group() if m.group() in theirs
        else f"<hidden {int(m.group(1))}>" if m.group(1) else MASK, proposed)
    if Counter(_LIKE_A_MARK.findall(MARK.sub("", text))) - Counter(
            _LIKE_A_MARK.findall(MARK.sub("", shown))):
        return None
    if not MARK.search(text) and _COLUMN not in text:
        return text
    if _HELD in text or _HELD in current:
        return None
    # One that is stored as a mark stands for itself: a note on how Flo works
    own = set(MARK.findall(current))
    marks = MARK.findall(shown)
    stands = {m: m if m in own else _numbers.value(int(m[8:-1] or 0))
              for m in marks if m != MASK or m in own}
    if len(stands) < len(set(marks)) or None in stands.values():
        return None
    before = _with_columns(shown, current, [stands[m] for m in marks])
    if before is None:
        return None
    if _COLUMN in text:
        text = _columns_back(text, shown, before)
    asked = MARK.findall(text)
    if MASK not in stands and len(stands) == 1:     # there is only one
        asked = [marks[0] if m == MASK else m for m in asked]
    if Counter(asked) - Counter(marks):
        return None
    now = _Marked(MARK.sub(_HELD, text), [stands[m] for m in asked])
    was = _Marked(MARK.sub(_HELD, before), [stands[m] for m in marks])
    if not _Allowed(now, was)():
        return None
    # The other lines of a private key would stay where they were, when the
    # one it begins on is moved in or out
    margins = {(m.value, was.depths[m.line]) for m in was.marks}
    if any("\n" in m.value and (m.value, now.depths[m.line]) not in margins
           for m in now.marks):
        return None
    return _put_in(now.text, [stands[m] for m in asked])


def _with_columns(shown: str, current: str, secrets: list[str]
                  ) -> Optional[str]:
    """`shown` with the names that `<column>` is in the place of; None when it
    is not how `current` is shown."""
    full = _put_in(MARK.sub(_HELD, shown), secrets)
    if full == current:
        return shown
    seen, real = full.split("\n"), current.split("\n")
    if _COLUMN not in shown or len(seen) != len(real):
        return None
    names: list[Optional[str]] = []
    for a, b in zip(seen, real):
        if _COLUMN in a:
            names += _aligned(a, b)
        elif a != b:
            return None
    parts = shown.split(_COLUMN)
    if len(parts) != len(names) + 1:
        return None                 # there is one in a secret
    return "".join(a + b for a, b in zip(
        parts, [*(_COLUMN if n is None else n for n in names), ""]))


def _the_same_ends(now, was) -> tuple[int, int]:
    """How many lines are the same at the start of two texts, and at the end,
    without one that could be counted as either. Or how many characters."""
    ends = min(len(now), len(was))
    first = next((i for i in range(ends) if now[i] != was[i]), ends)
    last = next((i for i in range(ends) if now[-1 - i] != was[-1 - i]), ends)
    both = max(0, first + last - ends)
    return first - both, last - both


def _columns_back(text: str, shown: str, before: str) -> str:
    """`text` with the names that `Disclosure` left `<column>` for, in the
    lines a model copied as they were. One in a line it changed stays, for the
    caller to turn down."""
    now, was, real = text.split("\n"), shown.split("\n"), before.split("\n")
    stood: dict[str, set] = {}
    for a, b in zip(was, real):
        if _COLUMN in a:
            stood.setdefault(_key(a), set()).add(tuple(_aligned(a, b)))
    first, last = _the_same_ends(now, was)
    for at, line in enumerate(now):
        if _COLUMN not in line:
            continue
        if at < first:
            now[at] = real[at]
        elif at >= len(now) - last:
            now[at] = real[at - len(now)]
        else:
            names = stood.get(_key(line), set())
            if len(names) == 1 and None not in (names := names.pop()):
                now[at] = "".join(
                    a + b for a, b in zip(line.split(_COLUMN), [*names, ""]))
    return "\n".join(now)


def _aligned(shown: str, real: str) -> list[Optional[str]]:
    """What stands in `real` where `shown` has `<column>`. The text between
    two may turn up in a name as well, so it is looked for from both ends, and
    only what comes out the same is certain."""
    parts = shown.split(_COLUMN)
    count = len(parts) - 1
    first, last = len(parts[0]), len(real) - len(parts[-1])
    if last <= first or not real.startswith(parts[0]) \
            or not real.endswith(parts[-1]):
        return [None] * count
    forwards, at = [], first
    for part in parts[1:-1]:
        found = real.find(part, at + 1, last)
        if found < 0:
            return [None] * count
        forwards.append((at, found))
        at = found + len(part)
    forwards.append((at, last))
    backwards, at = [], last
    for part in reversed(parts[1:-1]):
        found = real.rfind(part, first, at - 1)
        if found < 0:
            return [None] * count
        backwards.append((found + len(part), at))
        at = found
    backwards.append((first, at))
    return [real[a:b] if (a, b) == other else None
            for (a, b), other in zip(forwards, reversed(backwards))]


def _key(line: str) -> str:
    """A line is the same one further in, or with a comma after it."""
    return line.strip().rstrip(",;").rstrip()


class _Mark(NamedTuple):
    line: int
    at: int                     # in the line
    nth: int                    # of the marks on its line
    value: str


class _Place(NamedTuple):
    """What stands beside a secret, as far as it says whose it is."""
    name: str                   # what the secret goes by
    scheme: str                 # of the address it is in
    servers: dict               # host: its port, or ""
    ports: frozenset
    users: frozenset
    words: frozenset            # the rest of the statement
    near: frozenset             # and of the innermost bracket
    bare: frozenset             # those with no name of their own
    under: frozenset            # `live`, for {"live": {"password": …}}
    chosen: bool                # `… if env == "live" else …`


class _Block(NamedTuple):
    """What the lines around a secret say about whose it is."""
    servers: frozenset
    ports: frozenset
    users: frozenset
    begins: frozenset           # `[live]`, `"live": {`, `def live():`


class _Marked:
    """A text with one character for each secret in it, line by line."""

    def __init__(self, text: str, values: list[str]) -> None:
        self.text = text
        self.lines = text.split("\n")
        self.keys = [_key(line) for line in self.lines]
        # ...and one of the same name is the next block's
        self.fields = [re.split("[=:]", key, maxsplit=1)[0].rstrip()
                       .removeprefix("- ") for key in self.keys]
        self.depths = [len(line) - len(line.lstrip()) for line in self.lines]
        # `- name: x` begins an entry when what is in it follows further in;
        # in a list of plain lines, `- Host: x` is one like the others
        self._entries, deeper = [False] * len(self.keys), -1
        for index in range(len(self.keys) - 1, -1, -1):
            if self.keys[index]:
                self._entries[index] = self.keys[index].startswith("- ") \
                    and deeper > self.depths[index]
                deeper = self.depths[index]
        self.marks: list[_Mark] = []
        self._starts, at, left = [], 0, iter(values)
        for index, line in enumerate(self.lines):
            self._starts.append(at)
            at += len(line) + 1
            if _HELD in line:
                self.marks += [
                    _Mark(index, m.start(), nth, next(left))
                    for nth, m in enumerate(re.finditer(_HELD, line))]
        self._places: dict[_Mark, Optional[_Place]] = {}
        self._blocks: dict[int, _Block] = {}
        self._called: dict[int, dict] = {}
        self._pairs: Optional[dict[int, list[tuple[int, int]]]] = None
        self._said: Optional[Counter] = None
        self._words: Optional[frozenset] = None

    def position(self, mark: _Mark) -> int:
        return self._starts[mark.line] + mark.at

    # -- the lines around it ------------------------------------------------------

    def _around(self, line: int) -> Iterable[str]:
        """The other lines of the block a line is in, and of those further up
        only what the block itself is in. A blank line ends it, unless no
        server has been named yet."""
        named = self._names_a_server(self.keys[line])
        depth, item = self.depths[line], self._entries[line]
        inside = not item           # above `- password: x` is another entry
        for at in range(line - 1, max(-1, line - 1 - _FAR), -1):
            key = self.keys[at]
            if not key:
                if depth == 0 and named:
                    break
                continue
            if inside and self.fields[at] == self.fields[line]:
                break               # the next block, and nothing between
            shallower = self.depths[at] < depth
            if inside or shallower:
                named = named or self._names_a_server(key)
                yield key
            if shallower:
                depth, inside = self.depths[at], False
            if depth == 0 and (shallower or _HEADING.fullmatch(key)):
                break
        depth = self.depths[line]
        for at in range(line + 1, min(len(self.keys), line + 1 + _FAR)):
            key = self.keys[at]
            if not key and (depth or not named):
                continue
            closes = self.depths[at] < depth
            if not key or self.fields[at] == self.fields[line] \
                    or _HEADING.fullmatch(key) \
                    or self.depths[at] <= depth and self._entries[at] \
                    or closes and key[0] not in ")]}":
                break
            named = named or self._names_a_server(key)
            yield key
            if closes:
                break

    @staticmethod
    def _names_a_server(key: str) -> bool:
        return any(kind == 0 for kind, _what in _says(key))

    def block(self, line: int) -> _Block:
        if line not in self._blocks:
            said: list[set] = [set(), set(), set(), set()]
            for key in self._around(line):
                for kind, what in _says(key):
                    said[kind].add(what)
            self._blocks[line] = _Block(*map(frozenset, said))
        return self._blocks[line]

    def called(self, line: int) -> dict:
        """What the lines around a secret, and its own, call each server and
        user they name."""
        if line not in self._called:
            out = self._called[line] = {}
            for key in (*self._around(line), self.keys[line]):
                for field, what in _calls(key):
                    out.setdefault(field, set()).add(what)
        return self._called[line]

    @cached_property
    def servers(self) -> dict:
        return _whose_it_is(self.text.replace("'", '"'))[0]

    @cached_property
    def ports(self) -> frozenset:
        return frozenset(_PORT.findall(self.text.replace("'", '"')))

    def count(self, kind: int, what: str) -> int:
        """How many lines say this."""
        if self._said is None:
            self._said = Counter(s for key in self.keys if key
                                 for s in _says(key))
        return self._said[kind, what]

    def has_word(self, word: str) -> bool:
        if self._words is None:
            self._words = frozenset(re.findall(r"[\w.\-]+", self.text.lower()))
        return word in self._words

    # -- the statement it is in ---------------------------------------------------

    def place(self, mark: _Mark) -> Optional[_Place]:
        """Where a secret stands; None when nothing gives it a name."""
        if mark not in self._places:
            self._places[mark] = self._place(mark)
        return self._places[mark]

    def _place(self, mark: _Mark) -> Optional[_Place]:
        text = self.text
        position = self.position(mark)
        begins = max(self._starts[mark.line], position - _WIDE // 2)
        ends = min(self._starts[mark.line] + len(self.lines[mark.line]),
                   position + _WIDE // 2)
        line, at = text[begins:ends].replace("'", '"'), position - begins
        name, scheme, own = "", "", None
        for found in _in_addresses(line):
            if found.start <= at < found.end:
                name, scheme = found.place[:2]
                if name == "address":
                    own = found.place[2:]
                    ends_at = _ADDRESS_STOPS.search(line, at)
                    rest = line[at + 1:ends_at.start() if ends_at else None]
        pairs = self._brackets(position)
        if not name:
            before = line[max(0, at - 160):at]
            named = _NAMED.search(before) or _FLAGGED.search(before)
            if named is not None:
                name = named.group(1)
            elif pairs:             # smtp.login("bob", "
                opened = max(pairs[0][0], begins)
                name = re.search(r"[\w.]*\Z", text[max(begins, opened - 60):opened]
                                 ).group() + text[opened:position]
            else:
                return None
        parts = [(a, b + 1) for a, b in pairs]
        first, last = parts[-1] if parts else (begins, ends)
        # ...and the whole statement, unless it is a page of its own
        first = text.rfind("\n", 0, first) + 1
        last = text.find("\n", last)
        last = last if last >= 0 else len(text)
        parts.append((first, last) if last - first <= _WIDE
                     else parts[-1] if parts else (begins, ends))
        whose: tuple = {}, frozenset(), frozenset()
        if own is not None:
            whose = _whose_it_is(f'"x://{own[0]}@{own[1]}"')
            # `@evil\@db/x` and `@db/x?host=evil` go somewhere else
            whose[0].update(dict.fromkeys(
                [rest[:max(0, rest.find("@" + own[1]))],
                 *map(str.lower, _ELSEWHERE.findall(rest))], ""))
            whose[0].pop("", None)
        part, near = "", None
        for a, b in parts:          # the nearest bracket that names a server
            part = _without_others(text[a:b].replace("'", '"'), position - a)
            near = _the_words(part) if near is None else near
            if own is None and not whose[0]:
                whose = _whose_it_is(part)
        under = (re.search(r"([\w.\-]+)\"?\s{0,9}[:=]\s{0,9}\Z",
                           text[max(0, a - 80):a].replace("'", '"'))
                 for a, _b in pairs if text[a] in "{[")
        name = name.replace("'", '"').lower()
        return _Place(
            "password" if name in ("pw", "pwd", "passwd", "pass") else name,
            scheme, *whose, _the_words(part) - {name}, near - {name},
            _the_words(_SAID_BY_NAME.sub(" ", part)) - {name},
            frozenset(m.group(1).lower() for m in under if m is not None),
            re.search(r"\belse\b", part) is not None)

    def _brackets(self, position: int) -> list[tuple[int, int]]:
        """The pairs of brackets around a secret, the innermost first, as far
        as they are not too far apart to be one statement."""
        if self._pairs is None:
            self._pairs = {}
            opened: list[list] = []
            for m in re.finditer(rf"[()\[\]{{}}{_HELD}]", self.text):
                what = m.group()
                if what in "([{":
                    opened.append([what, m.start(), []])
                elif what == _HELD:
                    for one in opened[-8:]:
                        one[2].append(m.start())
                elif any(one[0] == "([{"[")]}".index(what)] for one in opened):
                    while opened:
                        kind, start, inside = opened.pop()
                        if kind == "([{"[")]}".index(what)]:
                            if m.start() - start <= _WIDE:
                                for at in inside:
                                    self._pairs.setdefault(at, []).append(
                                        (start, m.start()))
                            break
        return self._pairs.get(position, [])


def _plain(text: str) -> str:
    """`Server%3Dlive%3BUid%3Detl` as it reads."""
    return re.sub("%(3B|3D|2C|3A|26)", lambda m: chr(int(m.group(1), 16)),
                  text, flags=re.IGNORECASE) if "%" in text else text


def _whose_it_is(text: str) -> tuple[dict, frozenset, frozenset]:
    """The `(servers, ports, users)` a piece of text names."""
    text = _plain(text)
    servers: dict[str, str] = {}
    users = {(m.group(1) or m.group(2) or "").lower()
             for m in _LOGIN_NAME.finditer(text)}

    def add(host: str) -> None:
        ported = _WITH_PORT.fullmatch(host)
        if ported is not None:
            host = ported.group(1) + (ported.group(3) or "")
        if host and _HELD not in host:
            port = ported.group(2) if ported is not None else ""
            servers[host.lower()] = port or servers.get(host.lower(), "")

    for m in _IN_ADDRESS.finditer(text):
        user, _at, host = m.group(1).rpartition("@")
        users.add(user.partition(":")[0].lower())
        add(host)
    for m in _SERVER.finditer(text):
        value = m.group(1) or m.group(2) or ""
        if "://" not in value:
            add(value)
    for m in _LIKE_A_HOST.finditer(text):
        if not _A_FILE_NAME.search(m.group()):
            add(m.group())
    return servers, frozenset(_PORT.findall(text)), frozenset(
        u for u in users if u and _HELD not in u)


@lru_cache(maxsize=16384)
def _says(key: str) -> tuple[tuple[int, str], ...]:
    """What a line says about whose the secrets near it are, each with its
    place in a `_Block`."""
    servers, ports, users = _whose_it_is(key[:_WIDE].replace("'", '"'))
    return (*((0, s) for s in servers), *((1, p) for p in ports),
            *((2, u) for u in users),
            *([(3, key)] if _BEGINS.fullmatch(key) else ()))


@lru_cache(maxsize=16384)
def _calls(key: str) -> tuple[tuple[tuple[int, str], str], ...]:
    """The servers and users on a line, each with what it is called there:
    `LIVE_HOST = live.db`."""
    return tuple(
        ((kind, m.group(1).lower()), what)
        for m in _FIELD.finditer(_plain(key[:_WIDE]).replace("'", '"'))
        for kind, said in enumerate(_whose_it_is(m.group())) if kind != 1
        for what in said)


def _the_words(text: str) -> frozenset:
    """What else a line says, and may say whose the secret on it is."""
    return frozenset(
        word for word in map(str.lower, _A_WORD.findall(
            _HARMLESS.sub(" ", _plain(text))))
        if word.strip(".-+/\\#@!") and _HELD not in word
        and not re.fullmatch(r"[\d.]+|true|false|none|null|yes|no", word))


def _without_others(line: str, at: int) -> str:
    """A line without the other entries of the lists and mappings the secret
    is in, and without any brackets that hold another secret and not this one:
    those have servers of their own."""
    opened: list[tuple[int, int]] = []      # where, and the marks before it
    groups: list[tuple[int, int, int]] = []
    beside: dict[int, str] = {}     # list or mapping: what the secret's own
    marks = 0                       # entry in it begins with
    for m in re.finditer(rf"[()\[\]{{}}{_HELD}]", line):
        index, what = m.start(), m.group()
        if what == _HELD:
            marks += 1
        elif what in "([{":
            opened.append((index, marks))
        elif opened:
            start, before = opened.pop()
            parent = opened[-1][0] if opened else -1
            if start < at < index:
                if parent >= 0 and line[parent] in "[{":
                    beside[parent] = line[start]
            elif marks > before:
                groups.append((start, index, -2))
            else:
                groups.append((start, index, parent))
    drop: list[tuple[int, int]] = []
    for start, end, parent in sorted(groups):
        if (parent == -2 or beside.get(parent) == line[start]) \
                and not (drop and start < drop[-1][1]):
            drop.append((start, end))
    out, since = [], 0
    for start, end in drop:
        out.append(line[since:start])
        since = end
    return "".join(out + [line[since:]])


def _same_kind(now: str, was: str) -> bool:
    """postgres:// and postgresql+psycopg2:// are the same, and https:// is no
    worse than http://."""
    now, was = now.partition("+")[0], was.partition("+")[0]
    return now == was or (was, now) in (
        ("postgres", "postgresql"), ("postgresql", "postgres"),
        ("http", "https"), ("ws", "wss"), ("ftp", "ftps"))


def _swapped(now: frozenset, was: frozenset) -> bool:
    """Whether something was put in the place of something else. A part may be
    added, or left out."""
    return bool(now - was and was - now)


class _Allowed:
    """Whether every secret in a text a model wrote still belongs to what it
    belonged to."""

    def __init__(self, now: _Marked, was: _Marked) -> None:
        self.now, self.was = now, was
        self._stood: dict[str, list[_Mark]] = {}
        self._at = {was.position(m): m.value for m in was.marks}
        for mark in was.marks:
            self._stood.setdefault(mark.value, []).append(mark)
        # one line can be all of a text, with thousands of secrets in it
        self._first, self._last = _the_same_ends(now.lines, was.lines)
        self._starts, self._ends = _the_same_ends(now.text, was.text)
        self._fields = Counter(now.fields) | Counter(was.fields)

    def __call__(self) -> bool:
        return all(self._untouched(mark) or any(
            self._belongs(mark, was) for was in self._stood[mark.value])
            for mark in self.now.marks)

    def _untouched(self, mark: _Mark) -> bool:
        """Far from every change, and so where it was."""
        at, more = self.now.position(mark), len(self.was.text) - len(self.now.text)
        count = len(self.now.lines)
        # further than any line around it, or nowhere but on this very one
        only = mark.line == self._first == count - 1 - self._last \
            and count == len(self.was.lines)
        for far, lines, moved in (
                (at + _WIDE < self._starts, self._first - mark.line, 0),
                (at - _WIDE >= len(self.now.text) - self._ends,
                 mark.line + 1 - count + self._last, more)):
            if far and (only or lines > _FAR):
                return self._at.get(at + moved) == mark.value
        return False

    def _belongs(self, mark: _Mark, stood: _Mark) -> bool:
        now, was = self.now.place(mark), self.was.place(stood)
        same = self.now.keys[mark.line] == self.was.keys[stood.line] \
            and mark.nth == stood.nth
        if now is None or was is None:
            return same
        if not same and not self._still_says(now, was, mark, stood):
            return False
        if was.users and not now.users <= was.users:
            return False
        if now.servers.keys() != was.servers.keys():
            return self._taken_apart(now, was, mark, stood)
        if not was.ports <= now.ports or any(
                port not in ("", now.servers[host])
               for host, port in was.servers.items()):
            return False
        if self._renamed(self.now.called(mark.line),
                         self.was.called(stood.line)):
            return False
        if now.servers:
            return not _swapped(now.bare, was.bare)
        # `connect(LIVE, password=…)` over several lines
        if _swapped(now.near & now.bare, was.near & was.bare) or any(map(self.was.has_word, now.near - was.near)) \
                and was.near - now.near:
            return False
        return self._in_its_block(mark, stood)

    def _still_says(self, now: _Place, was: _Place, mark: _Mark,
                    stood: _Mark) -> bool:
        """Whether a line that was changed still means the same by it."""
        if now.name != was.name or not _same_kind(now.scheme, was.scheme) \
                or now.chosen or was.chosen:
            return False
        # A quote in a secret is written for the string it stands in
        if re.search(r"[\"'\\{}]", mark.value) and self._quoting(
                self.now, mark) != self._quoting(self.was, stood):
            return False
        if re.search("[%{}]", mark.value) and _FILLS_IN.search(
                self.now.lines[mark.line], mark.at) and not _FILLS_IN.search(
                self.was.lines[stood.line], stood.at):
            return False
        if not was.under <= now.under | now.words or any(
                map(self.was.has_word, now.under - was.under - was.words)):
            return False            # {"live": …, "test": {"password": …}}
        if now.servers or was.servers:
            return True
        # what a password is under may be written before it, and the reverse
        return not _swapped(now.words | now.under, was.words | was.under) \
            and not _swapped(now.near | now.under, was.near | was.under)

    @staticmethod
    def _quoting(text: _Marked, mark: _Mark) -> list[str]:
        return _LITERAL_BEGINS.findall(text.lines[mark.line][:mark.at])[-1:]

    def _taken_apart(self, now: _Place, was: _Place, mark: _Mark,
                     stood: _Mark) -> bool:
        """Whether a secret has only been taken out of a call and given a name
        (`password = …` before `connect(host="db", password=password)`), or
        put into one. The server has to be the only one near it."""
        if now.servers and was.servers or not was.ports <= self.now.ports:
            return False
        named = frozenset(now.servers or was.servers)
        other = self.was.block(stood.line) if now.servers \
            else self.now.block(mark.line)
        if other.servers == named:
            return True
        # or the only one there is
        return not other.servers and self.now.servers.keys() \
            == self.was.servers.keys() == named

    def _renamed(self, now: dict, was: dict) -> bool:
        """Whether `LIVE_HOST` was one server, and is another the text has."""
        return any(self.was.count(field[0], what)
                   for field in now.keys() & was.keys()
                   for what in now[field] - was[field])

    def _in_its_block(self, mark: _Mark, stood: _Mark) -> bool:
        """Whether a line that does not name a server stands among the lines
        of the one it belonged to. A server on a line of its own may be given
        another name there, but not one that another block goes by."""
        now, was = self.now.block(mark.line), self.was.block(stood.line)
        for kind in (0, 2):         # servers, users
            if any(self.was.count(kind, w) for w in now[kind] - was[kind]) \
                    or now[kind] and any(
                        self.now.count(kind, w) >= self.was.count(kind, w)
                        for w in was[kind] - now[kind]):
                return False
        if any(self.was.count(0, s) == 1 for s in now.servers & was.servers):
            return True
        # Nothing but what the block is called tells it from another one
        kinds = [1] if self._fields[self.was.fields[stood.line]] < 2 else [1, 3]
        return not any(
            0 < self.was.count(kind, w) >= self.now.count(kind, w)
            for kind in kinds for w in now[kind] - was[kind])


# ------------------------------------------------------------ what a flow holds

_TEXT_TYPES = frozenset({"string", "text", "columns", "password",
                         "file_open", "file_save", "folder_open"})
_NAMED_TYPES = frozenset({"password", "string", "text"})


def _texts(node):
    """`(setting, value)` for each of a step's settings that holds text."""
    for spec in node.spec.params:
        value = node.params.get(spec.name, spec.default)
        if spec.type in _TEXT_TYPES and isinstance(value, str) and value:
            yield spec, value


def _is_password(spec) -> bool:
    """A password box, or a text box called one: Read PDF's **Password** is
    ordinary text, so that it can take a variable."""
    return spec.type == "password" or (
        spec.type in _NAMED_TYPES and is_secret_name(spec.name))


def found_in(text: str, code: bool = False, strict: bool = False) -> set[str]:
    """The secrets in a piece of text that are worth looking for elsewhere."""
    out = set()
    for f in _find(text, code, strict):
        if f.seek:
            value = text[f.start:f.end].strip()
            out |= {value, unquote(value) if f.place else value}
    return out


def _inside(value: str) -> set[str]:
    """Every secret in a value, brackets and all, also one that may not be
    worth looking for elsewhere: the password in a connection string. Not an
    ordinary word."""
    found = {text for f in _find(value) for text in (
        value[f.start:f.end].strip(), unquote(value[f.start:f.end]))}
    found |= {text[1:-1] for text in found      # PWD={correct;horse}
              if text[:1] + text[-1:] == "{}"}
    return {text for text in found if not _everyday(text)}


def _referred(graph, given: Mapping[str, str] = {}
              ) -> tuple[set[str], dict[str, str]]:
    """`(environment variables, variables of the flow with their values)` that
    stand where a secret goes, whatever they are called: a password box, a
    header, the password of an address. `given` as in `of_a_run`."""
    from .core.varlinks import PATTERN, declared_values

    names: dict[bool, set[str]] = {True: set(), False: set()}
    for node in graph.nodes.values():
        for spec, value in _texts(node):
            if "${" not in value:
                continue
            if _is_password(spec):
                for env, name in PATTERN.findall(value):
                    names[bool(env)].add(name)
                continue
            # Put one character in place of each reference, and see which are
            # taken for a secret. Then what it stands for: `?key=…` takes the
            # name of a region as readily as a key.
            for stands_for in (lambda name: _HELD, lambda name: str(
                    (graph.env or {}).get(name, "")).strip() or _HELD):
                filled, places, since = "", [], 0
                for m in PATTERN.finditer(value):
                    filled += value[since:m.start()]
                    since, at = m.end(), len(filled)
                    filled += stands_for(m.group(2)) if m.group(1) else _HELD
                    places.append((at, len(filled), *m.groups()))
                for f in _find(filled + value[since:],
                               strict=about_headers(spec.name)):
                    for start, end, env, name in places:
                        if f.start < end and start < f.end:
                            names[bool(env)].add(name)
    if not names[False]:
        return names[True], {}
    declared = {**declared_values(graph), **given}
    said: dict[str, str] = {}
    todo = list(names[False])
    while todo:                     # db_login = ${env:DB_LOGIN}
        name = todo.pop()
        if name not in said:
            said[name] = str(declared.get(name, "")).strip()
            for env, inner in PATTERN.findall(said[name]):
                if env:
                    names[True].add(inner)
                else:
                    todo.append(inner)
    return names[True], said


# GOOGLE_APPLICATION_CREDENTIALS is where the key is, not the key
_A_FILE = re.compile(r"(?:[A-Za-z]:[\\/]|~/).*|/.*\.\w{1,5}")


def values(graph) -> frozenset[str]:
    """The secret values this flow can reach: see `named`."""
    return frozenset(named(graph))


def named(graph) -> dict[str, str]:
    """`{value: name}` for each secret this flow can reach through its .env
    file and the environment.

    Both hold ordinary settings too (`REGION=North`, `PATH`), so a value
    counts only when its name says it is a secret, when a setting that takes a
    password refers to it, or for the part of it that is one, like the
    password in a database address. Values typed into the flow itself are not
    here: they are in the project file whatever anyone does. See `typed`.

    A password that is an ordinary word is not here either: looking for
    "invoices" would leave every result about invoices out of the project.
    See `_is_env_secret`.
    """
    referred, _said = _referred(graph)
    out: dict[str, str] = {}
    for name, value in (graph.env or {}).items():
        value = str(value).strip()
        if len(value) < SHORTEST or _A_FILE.fullmatch(value):
            continue
        inside = _inside(value)
        if name in referred and not _everyday(value) \
                or _is_env_secret(name, value) \
                or inside and _env_name_says(name) >= _LIKELY:
            out[value] = name
        out.update(dict.fromkeys(inside, name))
    for provider in ("anthropic", "openai"):
        name = provider_key(provider)
        value = os.environ.get(name, "").strip()
        if not _everyday(value):    # "ollama", for a server that takes any
            out[value] = name
    return {v: name for v, name in out.items() if len(v) >= SHORTEST}


# In a User Form's fields, "name|password|label|default", the default: the
# form shows it as dots. A column in quotes may have a | in it.
_FORM_COLUMN = r'(?:"(?:[^"\n]|"")*"[^|\n]*|[^|\n]*)'
_DOTTED = re.compile(
    rf'^({_FORM_COLUMN}\|[ \t]*"?password[ \t]*\*?"?[ \t]*\|{_FORM_COLUMN}\|)'
    rf'({_FORM_COLUMN})', re.IGNORECASE | re.MULTILINE)


def _shows_dots(node, spec) -> bool:
    """Whether the box on a control's card shows dots instead of the value, as
    a Text step's does with "Hide what is typed" on. Whoever ticked that
    doesn't want to see it anywhere else either."""
    if spec.name != "value" or node.spec.card != "control":
        return False
    masked = node.spec.param("mask")
    return masked is not None and bool(node.params.get("mask", masked.default))


def without_dotted(node, spec, value):
    """A step's setting with a mark for what its card shows as dots: all of
    it, or the defaults of the password fields in a User Form's. A
    `${env:NAME}` stays, which is where the password is and not what it is."""
    def cover(text: str) -> str:
        return text if not text.strip() or only_refers(text) else mark(text)

    if not isinstance(value, str):
        return value
    if _shows_dots(node, spec):
        return cover(value)
    if node.spec.card == "form" and spec.name == "fields":
        return _DOTTED.sub(lambda found: found[1] + cover(found[2]), value)
    return value


def in_dots(node) -> Iterable[str]:
    """What was typed into a step and is shown as dots on its card: see
    `without_dotted`. For a User Form also what was submitted last."""
    for spec in node.spec.params:
        if _shows_dots(node, spec):
            yield str(node.params.get(spec.name, spec.default) or "")
    if node.spec.card != "form":
        return
    from .core.form import parse_form_schema
    try:
        entry = json.loads(node.params.get("value") or "{}")
    except (TypeError, ValueError):
        entry = {}
    # a line at a time: one with a mistake in it says nothing of the others
    for line in str(node.params.get("fields") or "").splitlines():
        try:
            fields = parse_form_schema(line)
        except ValueError:
            continue
        for field in fields:
            if field.kind == "password":
                yield field.default
                if isinstance(entry, dict):
                    yield str(entry.get(field.name) or "")


def typed(graph, given: Mapping[str, str] = {}) -> frozenset[str]:
    """The secrets typed into the flow: in password boxes and others that show
    dots, in addresses, headers and code, and in the variables used in any of
    those. Not one that is an ordinary word, number or name: that is masked
    where it was typed, and would hide a column if it were looked for
    elsewhere. `given` as in `of_a_run`."""
    out: set[str] = set()
    for node in graph.nodes.values():
        for spec, value in _texts(node):
            if not _is_password(spec):
                out |= found_in(value, strict=about_headers(spec.name))
            elif "${" not in value:
                out.add(value.strip())
        out.update(text.strip() for text in in_dots(node) if "${" not in text)
        if node.forked or not node.type_id.startswith("flograph."):
            out |= found_in(node.source or "", code=True)
    _names, said = _referred(graph, given)
    out.update(value for value in said.values() if "${" not in value)
    return _worth_seeking(out)


def typed_into(node, spec, value: Any) -> list[tuple[int, int]]:
    """Where in one setting of a step a password or key stands that was typed
    there: `(start, end)` of each. It is saved in the flow like the rest of
    the setting. Only what is surely one, as somebody is told of it."""
    if spec.type not in _TEXT_TYPES or not isinstance(value, str) \
            or value == spec.default or not value.strip():
        return []
    if _is_password(spec) or _shows_dots(node, spec):
        since = len(value) - len(value.lstrip())
        return [(f.start, f.end) for f in _pieces(value, since, len(value))]
    out: list[tuple[int, int]] = []
    for f in sorted(_find(value, strict=about_headers(spec.name))):
        if not (f.seek or f.place):
            continue
        if out and f.start < out[-1][1]:
            out[-1] = out[-1][0], max(out[-1][1], f.end)
        else:
            out.append((f.start, f.end))
    return out


#: What stands before a value and says what it is: `X-API-Key: `, `?token=`
_NAMED_BY = re.compile(r"([A-Za-z][\w.\-]{0,40})[\"']?\s{0,3}[:=]\s{0,3}[\"']?"
                       r"(?:[A-Za-z]{2,12}\s{1,3})?\Z")


def name_for(node, spec, value: str, start: int) -> str:
    """What to call, in the secrets file, the password or key that stands at
    `start` in a setting: the name the setting itself suggests, or one that
    says what it is."""
    from .core.varlinks import PATTERN

    if _is_password(spec):
        if spec.name == "api_key" and "provider" in node.params:
            return provider_key(str(node.params["provider"]))
        suggested = [name for env, name in PATTERN.findall(
            spec.placeholder or "") if env and name != "NAME"]
        name = suggested[0] if suggested else spec.name
    elif _shows_dots(node, spec):
        name = "PASSWORD"
    else:
        scheme = re.search(r"([A-Za-z][\w+.\-]{0,30})://[^/\s]*\Z",
                           value[:start])
        said = _NAMED_BY.search(value[:start])
        if scheme is not None:
            name = ("WEB_PASSWORD" if scheme[1].lower() in _WEB
                    else "DB_PASSWORD")
        elif said is None or said[1].lower() in _AUTH_NAMES:
            name = "API_TOKEN"
        else:
            name = said[1]
    name = re.sub(r"\W+", "_", name).strip("_").upper()
    # One that doesn't say so would be taken for an ordinary setting, and the
    # results it is in would be saved with the flow
    if _env_name_says(name) < _LIKELY:
        name = f"{name}_PASSWORD" if name else "PASSWORD"
    return name


def to_the_file(graph, node, spec, path) -> str:
    """Put each password or key typed into a setting in the secrets file at
    `path`, and give the setting's text with a reference in its place. The
    flow is left as it is. `OSError` or `ValueError` if the file can't take
    one of them."""
    from .core import dotenv
    from .core.varlinks import env_references

    text = str(node.params.get(spec.name) or "")
    held = dotenv.load(path)
    # A name some step asks for, and that isn't there yet, is for another
    # password: that step would take this one from now on.
    awaited = {name for other in graph.nodes.values()
               for name in env_references(other)} - set(held)
    out, since = "", 0
    for start, end in typed_into(node, spec, text):
        value = text[start:end]
        first = name_for(node, spec, text, start)
        name, number = first, 1
        # the same one again shares its name; another gets one of its own
        while (held.get(name, value) != value or name in awaited
               or os.environ.get(name, value) != value):
            number += 1
            name = f"{first}_{number}"
        if name not in held:
            dotenv.add(path, name, value)
            held[name] = value
        out += f"{text[since:start]}${{env:{name}}}"
        since = end
    return out + text[since:]


def _worth_seeking(found: Iterable[str]) -> frozenset[str]:
    return frozenset(v for v in found if len(v) >= SHORTEST
                     and not _everyday(v))


def of_a_run(graph, given: Mapping[str, str] = {},
             also: Iterable[str] = ()) -> frozenset[str]:
    """All that has to be hidden in what a run of this flow says: the secrets
    it can reach, those typed into it, and those among its variables. `given`
    are the ones it was started with, if they aren't in the flow yet, and
    `also` are secrets that nothing in it tells to be any."""
    from .core.varlinks import declared_values

    variables = {**declared_values(graph), **given}
    found = {value.strip() for name, value in variables.items()
             if is_secret_value(name, value)}
    found.update(value.strip() for value in also)
    for value in (*variables.values(), *(
            text for node in graph.nodes.values()
            for spec, text in _texts(node) if spec.type == "string")):
        found |= _inside(value)
    return values(graph) | typed(graph, given) | _worth_seeking(found)


def for_a_box(graph, given: Mapping[str, str]) -> set[str]:
    """Which of these variables, by name, a password box of this flow takes,
    if they are given one: that can be an ordinary word as well, which is not
    looked for (`typed`)."""
    from .core.varlinks import PATTERN

    return {name for node in graph.nodes.values()
            for spec, text in _texts(node) if _is_password(spec)
            for env, name in PATTERN.findall(text)
            if not env and given.get(name, "").strip()
            and not only_refers(given[name])}


# What stands between quotes in a line of code, also where the line ends first
_QUOTED = re.compile(r"""('''|\"\"\"|'|")(?:\\.|(?!\1).)*(?:\1|\Z)""")
# The same in a whole script, where a text can go over several lines. What is
# behind a # is none, though it may well have an apostrophe in it.
_A_TEXT = re.compile(
    r"""#[^\n]*|('''|\"\"\"|'|")(?:\\.|(?!\1).)*(?:\1|\Z)""", re.DOTALL)


@lru_cache(maxsize=16)
def _lines_in_texts(source: str) -> frozenset[int]:
    """The lines of some code that begin in the middle of a text. A step that
    prints a thousand tracebacks asks about the same few files each time."""
    found, line, at = set(), 1, 0
    for text in _A_TEXT.finditer(source):
        line, at = line + source.count("\n", at, text.start()), text.start()
        if text[1]:         # not where the file ends with it
            found.update(range(line + 1, line + 1 + source.count(
                "\n", at, text.end() - 1)))
    return frozenset(found)


def without_texts(line: str, source: str = "", number: int = 0) -> str:
    """A line of code with nothing left between its quotes, such as
    `connect('…', '…')`: a password typed there has no name to go by. If it is
    line `number` of `source` and begins in the middle of a text over several
    lines, it doesn't show where that ends, and nothing is left of it."""
    if number in _lines_in_texts(source):
        return "…"
    return _QUOTED.sub(lambda text: f"{text[1]}…{text[1]}"
                       if text[0] != 2 * text[1] else text[0], line)


# ------------------------------------------------------ on the way to the disk

def _in_base64(value: bytes) -> Iterable[bytes]:
    """What a value comes to in base64 whatever stands before it, as in the
    `user:password` of a Basic header. Which letters it is depends on how many
    bytes that is, by threes."""
    for before in range(3):
        coded = base64.b64encode(bytes(before) + value)
        sure = coded[(0, 2, 3)[before]:(before + len(value)) * 8 // 6]
        if len(sure) >= 8:          # fewer turn up by chance
            yield sure


def _forms(value: str) -> frozenset[bytes]:
    """A secret as it may lie in a pickle: as it is, in an address, in JSON,
    in a Basic header, or in a NumPy array of fixed-width text."""
    raw = value.encode("utf-8", "surrogatepass")
    texts = _in_other_words(value)
    if "\\" in value:               # out of a JSON file that is itself a key
        try:
            texts.add(json.loads(f'"{value}"'))
        except ValueError:
            pass
    return frozenset({
        *(text.encode("utf-8", "surrogatepass") for text in texts),
        *_in_base64(raw),
        value.encode("utf-32-le", "surrogatepass")})


def needles(values: Iterable[str]) -> tuple[bytes, ...]:
    """What a `Watch` has to look for to find these secrets."""
    return tuple({form for v in values if v for form in _forms(v)})


def beginnings(values: Iterable[str]) -> frozenset[str]:
    """How each of these secrets begins, in every way it may be written. For
    a text that may be cut off part of the way through one: see `begins`."""
    out = set()
    for value in values:
        out |= {value[:SHORTEST], repr(value)[1:SHORTEST + 1],
                *(form[:SHORTEST].decode("latin-1") for form in _forms(value))}
    return frozenset(out)


def begins(text: str, starts: "frozenset[str]") -> bool:
    """Whether a short text may hold one of the secrets `starts` is from."""
    return any(text[at:at + SHORTEST] in starts
               for at in range(len(text) - SHORTEST + 1))


class Watch:
    """Looks for secrets in bytes going past, whatever size they come in.

        watch = Watch(needles(values(graph)))
        watch.feed(chunk)               # once per write
        if watch.found: ...

    For a pickle, in which text is UTF-8, and in each of the ways that
    `_forms` knows. It cannot see into what is packed some other way, like a
    compressed picture.
    """

    _BLOCK = 1 << 20
    _SMALL = 1 << 16

    def __init__(self, needles: tuple[bytes, ...]) -> None:
        self._needles = needles
        self._overlap = max(map(len, self._needles), default=1) - 1
        self._held = bytearray()        # not searched yet, or an end to keep
        self._found = False

    def _search(self, data) -> None:
        if any(needle in data for needle in self._needles):
            self._found = True

    def feed(self, chunk: Any) -> None:
        if not self._needles or self._found:
            return
        if not isinstance(chunk, (bytes, bytearray)):
            # the pickler hands an array over as a buffer, not as bytes
            view = memoryview(chunk)
            if not view.nbytes:
                return
            chunk = view.cast("B") if view.c_contiguous else view.tobytes("A")
        held = self._held
        if len(chunk) < self._SMALL:
            # A pickle is mostly tiny writes: gather them, search in one go.
            held += chunk
            if len(held) >= self._SMALL:
                self._search(held)
                del held[:len(held) - self._overlap]
            return
        held += chunk[:self._overlap]   # for one lying across the join
        self._search(held)
        if isinstance(chunk, memoryview):
            for start in range(0, len(chunk), self._BLOCK):
                if self._found:
                    break
                self._search(bytes(
                    chunk[start:start + self._BLOCK + self._overlap]))
        else:
            self._search(chunk)
        held[:] = chunk[len(chunk) - self._overlap:]

    @property
    def found(self) -> bool:
        if not self._found and self._held:
            self._search(self._held)
        return self._found
