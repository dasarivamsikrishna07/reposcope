"""bm25v2: real Okapi BM25 over one snapshot, with identifier, symbol-name and file-path signals.

The `bm25` baseline stays unchanged so its results row is reproducible. This retriever fixes what
results/bm25-baseline/notes.md found wrong with it, each fix behind its own switch so every step is
a separate, measured row (results/bm25v2/notes.md):

``bm25v2-plain``  Okapi BM25 (k1 = 1.2, b = 0.75, Lucene's always-positive idf) instead of
                  ``ts_rank_cd(.., 32)``. Document frequencies are counted inside the snapshot, so a
                  term every symbol has ("self", "field") is worth almost nothing and a rare one
                  ("sqlmigrate") a lot; length normalisation stops giant symbols matching everything.
                  It is also the latency fix (see below).
``bm25v2-lean``   class symbols are scored on ``lean_tsv`` (path, qualname, header, docstring) instead
                  of the indexed text that also concatenates every member signature. Members are
                  their own symbols already; with them, 300-method test classes matched any issue.
``bm25v2-ident``  identifiers the issue names (query.py) get query weight ``ident_boost`` and a symbol
                  whose name is exactly one of them gets ``name_weight * idf(name)``.
``bm25v2``        plus a file-path field: query terms matching path tokens (``sqlmigrate`` ->
                  ``core/management/commands/sqlmigrate.py``) add their idf over the snapshot's files,
                  and a path the issue mentions (traceback frame, ``django/db/models/query.py``) adds
                  ``explicit_path_weight * ln(1 + files / matching files)`` to every symbol in it.
``*-notests``     drops test files from the candidate set (filters.py). An explicit prior, reported
                  with and without.

Scores add up as ``text_bm25 + path_field + name_bonus``. The weights are round numbers chosen
before the eval and not tuned on it (there is no dev split yet; tuning on the 140 eval instances
would overfit the table).

Latency. The baseline ranks every symbol matching an OR of all issue terms with ts_rank_cd; on django
that took 31 s on average. Here one pass unnests each symbol's tsvector and hash-joins it with the
query terms, which yields tf, df and document length in a single scan of the snapshot (~40k rows on
django); BM25 is then a GROUP BY over the matching (symbol, term) pairs. Document length is the
number of distinct lexemes in the tsvector (``length()``), the only length Postgres stores.
Collection statistics (N, average length) are cached per snapshot; snapshots are immutable.
"""
from __future__ import annotations

import math
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace

import psycopg

from .. import store
from .base import RankedSymbol, Retriever, register
from .filters import TEST_PATH_PATTERN, is_test_path, not_test_sql
from .query import LexicalQuery, build_query, path_matches, path_tokens


@dataclass(frozen=True)
class BM25Config:
    k1: float = 1.2
    b: float = 0.75
    lean_classes: bool = True        # score classes without their member signatures
    identifiers: bool = True         # boosted identifier terms + exact symbol-name bonus
    path_field: bool = True          # path-token field + explicit path mentions
    exclude_tests: bool = False      # filters.py prior
    ident_boost: float = 2.0
    name_weight: float = 2.0
    path_weight: float = 1.0
    explicit_path_weight: float = 2.0


def idf(n: float, df: float) -> float:
    """Lucene BM25 idf: ln(1 + (N - df + 0.5) / (df + 0.5)); never negative, even when df > N/2."""
    return math.log(1.0 + (n - df + 0.5) / (df + 0.5))


def path_scores(paths: Iterable[str], query: LexicalQuery, path_weight: float,
                explicit_weight: float, k1: float = 1.2, b: float = 0.75) -> dict[str, float]:
    """Per-file bonus: BM25 of the query over path tokens (a second field), plus explicit mentions.

    Each path is a short document of its directory and file-stem tokens (tf is always 1), scored with
    the same idf and length normalisation as the symbol text, so a long test path that happens to
    contain five common query words does not outscore ``sql/compiler.py`` for an issue naming
    ``SQLCompiler``. A mentioned path adds ``explicit_weight * ln(1 + files / matching files)`` to
    each file it matches: a full path names one file, a bare ``models.py`` is shared by many.
    """
    paths = list(paths)
    n = len(paths)
    if not n:
        return {}
    toks = {p: path_tokens(p) for p in paths}
    avg = sum(len(ts) for ts in toks.values()) / n or 1.0
    df: dict[str, int] = {}
    for ts in toks.values():
        for t in ts:
            if t in query.terms:
                df[t] = df.get(t, 0) + 1
    out: dict[str, float] = {}
    for p, ts in toks.items():
        norm = (k1 + 1) / (1 + k1 * (1 - b + b * len(ts) / avg))
        s = sum(query.terms[t] * idf(n, df[t]) for t in ts if t in df)
        if s:
            out[p] = path_weight * s * norm
    for mention in query.paths:
        hits = [p for p in paths if path_matches(p, mention)]
        for p in hits:
            out[p] = out.get(p, 0.0) + explicit_weight * math.log(1.0 + n / len(hits))
    return out


@contextmanager
def _session(conn: psycopg.Connection, **settings: str) -> Iterator[None]:
    """Transaction-local planner settings, restored afterwards so the caller's transaction is unchanged.

    jit off: the cost estimate of the ranking query (it cannot know how few lexemes match) crosses
    jit_optimize_above_cost, and LLVM inlining + optimisation then took 6.3 s of a 7.5 s query on
    django while executing it takes well under a second. work_mem: the (symbol, term) rows and the
    window sort fit in a few MB more than the 4 MB default; spilling them to disk is pure overhead.
    """
    old = {k: conn.execute("SELECT current_setting(%s)", (k,)).fetchone() for k in settings}
    for k, v in settings.items():
        conn.execute("SELECT set_config(%s, %s, true)", (k, v))
    try:
        yield
    finally:
        if conn.info.transaction_status != psycopg.pq.TransactionStatus.INERROR:  # else rollback resets
            for k, row in old.items():
                if row is not None:
                    conn.execute("SELECT set_config(%s, %s, true)", (k, row[0]))


_CACHE_MAX = 8


def _remember[K, V](cache: dict[K, V], key: K, value: V) -> V:
    if len(cache) >= _CACHE_MAX:
        cache.pop(next(iter(cache)))
    cache[key] = value
    return value


_STATS: dict[tuple[int, bool, bool], tuple[float, float]] = {}
_PATHS: dict[tuple[int, bool], list[str]] = {}


def _doc_expr(lean: bool) -> str:
    return "coalesce(s.lean_tsv, s.tsv)" if lean else "s.tsv"


def _scope(exclude_tests: bool) -> str:
    return f"AND {not_test_sql('sf.path')}" if exclude_tests else ""


def collection_stats(conn: psycopg.Connection, snap: int, lean: bool,
                     exclude_tests: bool) -> tuple[float, float]:
    """(N symbols, mean document length) of the snapshot as this configuration scores it."""
    key = (snap, lean, exclude_tests)
    if key in _STATS:
        return _STATS[key]
    with _session(conn, jit="off"):
        row = conn.execute(
            f"""
            SELECT count(*), coalesce(avg(length({_doc_expr(lean)})), 0)
            FROM (SELECT path, file_version_id FROM snapshot_files
                  WHERE snapshot_id = %(snap)s::int OFFSET 0) sf
            CROSS JOIN LATERAL (SELECT s.tsv, s.lean_tsv FROM symbols s
                                WHERE s.file_version_id = sf.file_version_id OFFSET 0) s
            WHERE true {_scope(exclude_tests)}
            """, {"snap": snap, "test_rx": TEST_PATH_PATTERN}).fetchone()
    assert row is not None
    return _remember(_STATS, key, (float(row[0]), float(row[1])))


def snapshot_paths(conn: psycopg.Connection, snap: int, exclude_tests: bool) -> list[str]:
    key = (snap, exclude_tests)
    if key in _PATHS:
        return _PATHS[key]
    paths = [str(r[0]) for r in conn.execute(
        "SELECT path FROM snapshot_files WHERE snapshot_id = %s::int ORDER BY path", (snap,)).fetchall()]
    if exclude_tests:
        paths = [p for p in paths if not is_test_path(p)]
    return _remember(_PATHS, key, paths)


_RANK_SQL = """
WITH q(term, w) AS (SELECT * FROM unnest(%(terms)s::text[], %(weights)s::float8[])),
tf AS MATERIALIZED (   -- one row per (symbol, matching query term); the only pass over tsvectors
    SELECT s.id, sf.path, m.term, m.tf, m.dl
    -- The OFFSET 0 fences pin the plan to: the snapshot's files by primary key, then each file's
    -- symbols by index (~40k rows on django). Left to itself the planner, which cannot estimate how
    -- few lexemes match, picked a filtered scan of the whole file-version index or a seq scan of all
    -- 630k symbols.
    FROM (SELECT path, file_version_id FROM snapshot_files
          WHERE snapshot_id = %(snap)s::int OFFSET 0) sf
    CROSS JOIN LATERAL (SELECT s.id, {doc} AS v FROM symbols s
                        WHERE s.file_version_id = sf.file_version_id OFFSET 0) s
    -- `= ANY(array)` is a hashed lookup (Postgres 14+); MATERIALIZED stores only these narrow rows,
    -- where an inlined plan sorted the window input with every row still carrying its tsvector.
    CROSS JOIN LATERAL (
        SELECT u.lexeme AS term, cardinality(u.positions)::float8 AS tf, length(s.v)::float8 AS dl
        FROM unnest(s.v) u
        WHERE u.lexeme = ANY(%(terms)s::text[])) m
    WHERE true {scope}
),
text_score AS (
    SELECT t.id, t.path,
           sum(q.w * ln(1 + (%(n)s - t.df + 0.5) / (t.df + 0.5))
               * t.tf * (%(k1)s + 1) / (t.tf + %(k1)s * (1 - %(b)s + %(b)s * t.dl / %(avgdl)s))) AS score
    FROM (SELECT tf.*, count(*) OVER (PARTITION BY term)::float8 AS df FROM tf) t
    JOIN q USING (term)
    GROUP BY t.id, t.path
),
named AS (   -- symbols whose name the issue spells out, with that name's frequency in the snapshot
    SELECT s.id, count(*) OVER (PARTITION BY s.name)::float8 AS c
    FROM snapshot_files sf JOIN symbols s ON s.file_version_id = sf.file_version_id
    WHERE sf.snapshot_id = %(snap)s::int AND s.name = ANY(%(names)s::text[]) {scope}
),
fb(path, bonus) AS (SELECT * FROM unnest(%(fpaths)s::text[], %(fbonus)s::float8[])),
ranked AS (
    SELECT ts.id, ts.path,
           ts.score + coalesce(fb.bonus, 0)
           + coalesce(%(wname)s * ln(1 + (%(n)s - nm.c + 0.5) / (nm.c + 0.5)), 0) AS total
    FROM text_score ts
    LEFT JOIN fb ON fb.path = ts.path
    LEFT JOIN (SELECT DISTINCT id, c FROM named) nm ON nm.id = ts.id
    ORDER BY total DESC, ts.path, ts.id
    LIMIT %(k)s
)
SELECT s.qualname, s.kind, r.path, s.start_line, s.end_line, r.total
FROM ranked r JOIN symbols s ON s.id = r.id
ORDER BY r.total DESC, r.path, s.qualname
"""


class BM25V2Retriever:
    def __init__(self, config: BM25Config | None = None, name: str = "bm25v2") -> None:
        self.config = config or BM25Config()
        self.name = name
        self._lean_ready: set[int] = set()

    def query(self, text: str) -> LexicalQuery:
        c = self.config
        return build_query(text, identifiers=c.identifiers, boost=c.ident_boost)

    def _ensure_lean(self, conn: psycopg.Connection, snap: int) -> None:
        if self.config.lean_classes and snap not in self._lean_ready:
            if store.backfill_lean_tsv(conn, snap):
                conn.commit()
            self._lean_ready.add(snap)

    def retrieve(self, conn: psycopg.Connection, snapshot_id: int, query: str,
                 k: int = 50) -> list[RankedSymbol]:
        c = self.config
        q = self.query(query)
        if not q.terms:
            return []
        self._ensure_lean(conn, snapshot_id)
        n, avgdl = collection_stats(conn, snapshot_id, c.lean_classes, c.exclude_tests)
        if n == 0:
            return []
        bonus = (path_scores(snapshot_paths(conn, snapshot_id, c.exclude_tests), q, c.path_weight,
                             c.explicit_path_weight, c.k1, c.b) if c.path_field else {})
        sql = _RANK_SQL.format(doc=_doc_expr(c.lean_classes), scope=_scope(c.exclude_tests))
        with _session(conn, jit="off", work_mem="64MB"):
            rows = conn.execute(sql, {
            "terms": list(q.terms), "weights": list(q.terms.values()), "snap": snapshot_id,
                "n": n, "avgdl": max(avgdl, 1e-9), "k1": c.k1, "b": c.b, "k": k,
                "names": list(q.names) if c.identifiers else [], "wname": c.name_weight,
                "fpaths": list(bonus), "fbonus": list(bonus.values()), "test_rx": TEST_PATH_PATTERN,
            }).fetchall()
        return [RankedSymbol(str(r[0]), str(r[2]), str(r[1]), int(r[3]), int(r[4]), float(r[5]))
                for r in rows]


# The ablation ladder: each name adds one change to the previous one (see the module docstring).
FULL = BM25Config()
VARIANTS: dict[str, BM25Config] = {
    "bm25v2-plain": replace(FULL, lean_classes=False, identifiers=False, path_field=False),
    "bm25v2-lean": replace(FULL, identifiers=False, path_field=False),
    "bm25v2-ident": replace(FULL, path_field=False),
    "bm25v2": FULL,
    "bm25v2-notests": replace(FULL, exclude_tests=True),
    "bm25v2-plain-notests": replace(FULL, lean_classes=False, identifiers=False, path_field=False,
                                    exclude_tests=True),
}


def _factory(name: str, config: BM25Config) -> None:
    @register(name)
    def make() -> Retriever:
        return BM25V2Retriever(config, name)


for _name, _config in VARIANTS.items():
    _factory(_name, _config)
