"""Turn issue text into a weighted lexical query: prose terms plus code identifiers the issue names.

Most SWE-bench issues name the code they are about: `SQLCompiler.get_order_by()`, a backticked
``ordering_parts``, a traceback frame ``File ".../django/db/models/query.py", line 10, in bulk_create``,
an ALL_CAPS setting. In a flat OR of every word those precise tokens weigh about as much as "field" or
"model". :func:`extract_identifiers` pulls them out so the bm25v2 retriever can (1) give their terms a
higher query weight, (2) reward symbols whose name is exactly one of them, and (3) reward files whose
path the issue mentions. Pure functions, no database, so every rule here has a unit test.

What counts as a code identifier (after URLs are removed):
  * anything inside inline backticks (minus Python keywords / very common builtins)
  * snake_case or _private or ALL_CAPS_WITH_UNDERSCORES   (contains ``_``)
  * CamelCase / mixedCase / ACRONYMCase                    (``QuerySet``, ``getX``, ``SQLCompiler``)
  * a call                                                 (``name(``)
  * a component of a dotted name                           (``models.Model`` -> ``models``, ``Model``)
  * the function of a traceback frame                      (``File "x.py", line 3, in func``)
Paths: any ``*.py`` token, including traceback frames, normalised to forward slashes.
Plain capitalised words ("Django", "When") and bare acronyms ("SQL", "URL") are not identifiers.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache

from ..store import _STOP, _TERM  # the baseline's tokenizer, so both retrievers see the same terms
from ..text import search_text

MAX_NAMES = 64
MAX_TERMS = 256

_URL = re.compile(r"\b(?:https?|ftp)://\S+|\bwww\.\S+")
_FRAME = re.compile(r'File "([^"\n]+?\.py)", line \d+, in ([A-Za-z_][A-Za-z0-9_]*)')
_PY_PATH = re.compile(r"(?<![\w/\\.-])(?:[A-Za-z]:)?[\w.\-/\\]*[\w\-]\.py\b")
_INLINE_CODE = re.compile(r"`([^`\n]+)`")
_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_CAMEL = re.compile(r"[a-z0-9][A-Z]|[A-Z]{2,}[a-z]")

# Never worth boosting: keywords, the receiver names, literals, and builtins that every file calls.
_NOT_NAMES = frozenset(
    "and as assert async await break class continue def del elif else except finally for from global "
    "if import in is lambda nonlocal not or pass raise return try while with yield self cls None True "
    "False print len str int float bool dict list set tuple object type super isinstance getattr "
    "setattr hasattr range args kwargs".split()
)


@dataclass(frozen=True)
class IssueIdentifiers:
    names: tuple[str, ...]   # case preserved, first-seen order, deduplicated
    paths: tuple[str, ...]   # mentioned .py paths, forward slashes, deduplicated


def _is_dotted_part(text: str, start: int, end: int) -> bool:
    before = start >= 2 and text[start - 1] == "." and (text[start - 2].isalnum() or text[start - 2] in "_)]")
    after = end + 1 < len(text) and text[end] == "." and (text[end + 1].isalpha() or text[end + 1] == "_")
    return before or after


def _is_code_like(text: str, start: int, end: int, ident: str, in_backticks: bool) -> bool:
    if len(ident) < 2 or ident in _NOT_NAMES:
        return False
    if in_backticks or "_" in ident or _CAMEL.search(ident):
        return True
    return text[end:end + 1] == "(" or _is_dotted_part(text, start, end)


def normalise_path(raw: str) -> str:
    p = raw.replace("\\", "/")
    p = re.sub(r"^[A-Za-z]:", "", p)
    return "/".join(seg for seg in p.split("/") if seg and seg != ".")


def extract_identifiers(text: str) -> IssueIdentifiers:
    text = _URL.sub(" ", text)
    names: dict[str, None] = {}
    paths: dict[str, None] = {}

    for m in _FRAME.finditer(text):
        paths.setdefault(normalise_path(m.group(1)), None)
        if m.group(2) not in _NOT_NAMES:
            names.setdefault(m.group(2), None)
    for m in _PY_PATH.finditer(text):
        p = normalise_path(m.group(0))
        if p:
            paths.setdefault(p, None)
    # paths are handled on their own: blank them so `query.py` does not read as a dotted name
    scan = _PY_PATH.sub(lambda m: " " * len(m.group(0)), text)

    code_spans = [(m.start(1), m.end(1)) for m in _INLINE_CODE.finditer(scan)]
    for m in _IDENT.finditer(scan):
        ident = m.group(0)
        inside = any(a <= m.start() and m.end() <= b for a, b in code_spans)
        if _is_code_like(scan, m.start(), m.end(), ident, inside):
            names.setdefault(ident, None)
    return IssueIdentifiers(tuple(list(names)[:MAX_NAMES]), tuple(paths))


def terms_of(text: str) -> list[str]:
    """Baseline tokenisation (store.search): identifier-split, lowercased, stopwords dropped, in order."""
    return list(dict.fromkeys(t for t in _TERM.findall(search_text(text).lower()) if t not in _STOP))


def path_stem(path: str) -> str:
    stem = path.rsplit("/", 1)[-1]
    return stem[:-3] if stem.endswith(".py") else stem


@dataclass(frozen=True)
class LexicalQuery:
    terms: dict[str, float]          # lexeme -> query weight (1.0 prose, `boost` for identifier terms)
    names: tuple[str, ...]           # exact symbol names to reward
    paths: tuple[str, ...]           # file paths the issue mentions


def build_query(text: str, *, identifiers: bool = True, boost: float = 2.0,
                max_terms: int = MAX_TERMS) -> LexicalQuery:
    """Weighted query. Identifier terms come first so the ``max_terms`` cap only ever drops prose."""
    prose = terms_of(text)
    if not identifiers:
        return LexicalQuery({t: 1.0 for t in prose[:max_terms]}, (), ())
    ids = extract_identifiers(text)
    boosted = terms_of(" ".join([*ids.names, *(path_stem(p) for p in ids.paths)]))
    terms: dict[str, float] = {}
    for t in boosted:
        terms[t] = boost
    for t in prose:
        terms.setdefault(t, 1.0)
    return LexicalQuery(dict(list(terms.items())[:max_terms]), ids.names, ids.paths)


@lru_cache(maxsize=1 << 16)   # snapshots of one repo share almost all their paths
def path_tokens(path: str) -> frozenset[str]:
    """Searchable tokens of a file path: directories and file stem, identifier-split (no ``py``)."""
    no_ext = path[:-3] if path.endswith(".py") else path
    return frozenset(terms_of(no_ext.replace("/", " ")))


def path_matches(snapshot_path: str, mentioned: str) -> bool:
    """One path is a segment-suffix of the other; a leading ``src/`` layout dir is ignored.

    ``src/_pytest/python.py`` matches ``/usr/lib/python3/site-packages/_pytest/python.py``, and
    ``django/db/models/query.py`` matches a bare ``query.py`` (weakly: callers divide the reward among
    all files that match). ``app/models.py`` from the reporter's project does not match
    ``django/contrib/auth/models.py``.
    """
    ps = [s for s in snapshot_path.split("/") if s]
    if ps and ps[0] == "src":
        ps = ps[1:]
    ms = [s for s in mentioned.split("/") if s]
    n = min(len(ps), len(ms))
    return n > 0 and ps[-n:] == ms[-n:]
