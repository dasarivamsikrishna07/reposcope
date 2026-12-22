"""Postgres storage: content-addressed file versions, snapshots, symbols and edges.

Layout (see docs/decisions/0002-content-addressed-index.md):
    repos â”€< snapshots â”€< snapshot_files >â”€ file_versions â”€< symbols
                                                       â””â”€â”€< edges
A file version is (repo, path, git blob sha). It is parsed once, ever. A snapshot (repo, commit)
only maps paths to file versions, so indexing a nearby commit costs a few rows per changed file.
"""
from __future__ import annotations

import os
import re
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass

import psycopg

from .parser import ParsedFile
from .text import search_text

DEFAULT_DSN = "postgresql://reposcope:reposcope@127.0.0.1:5433/reposcope"
EMBED_DIM = 384  # bge-small-en-v1.5; change together with the embedding model

SCHEMA = f"""
CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS repos (
    id   serial PRIMARY KEY,
    name text NOT NULL UNIQUE
);

CREATE TABLE IF NOT EXISTS snapshots (
    id         serial PRIMARY KEY,
    repo_id    int  NOT NULL REFERENCES repos(id) ON DELETE CASCADE,
    commit_sha text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (repo_id, commit_sha)
);

CREATE TABLE IF NOT EXISTS file_versions (
    id          bigserial PRIMARY KEY,
    repo_id     int  NOT NULL REFERENCES repos(id) ON DELETE CASCADE,
    path        text NOT NULL,
    blob_sha    text NOT NULL,
    module      text NOT NULL,
    parse_error boolean NOT NULL DEFAULT false,
    UNIQUE (repo_id, path, blob_sha)
);

CREATE TABLE IF NOT EXISTS snapshot_files (
    snapshot_id     int    NOT NULL REFERENCES snapshots(id) ON DELETE CASCADE,
    path            text   NOT NULL,
    file_version_id bigint NOT NULL REFERENCES file_versions(id) ON DELETE CASCADE,
    PRIMARY KEY (snapshot_id, path)
);
CREATE INDEX IF NOT EXISTS snapshot_files_fv ON snapshot_files (file_version_id);

CREATE TABLE IF NOT EXISTS symbols (
    id              bigserial PRIMARY KEY,
    file_version_id bigint NOT NULL REFERENCES file_versions(id) ON DELETE CASCADE,
    qualname   text NOT NULL,
    name       text NOT NULL,
    kind       text NOT NULL,
    parent     text,
    start_line int  NOT NULL,
    end_line   int  NOT NULL,
    signature  text NOT NULL,
    docstring  text NOT NULL,
    source     text NOT NULL,
    search     text NOT NULL,
    tsv        tsvector GENERATED ALWAYS AS (to_tsvector('simple', search)) STORED,
    embedding  vector({EMBED_DIM}),
    -- which encoder produced `embedding` (model + passage length + text layout). Vectors from
    -- different encoders live in different spaces; mixing them silently ruins dense ranking.
    embed_model text
);
-- migrate databases created before embed_model existed (checked first: ALTER TABLE takes an
-- exclusive lock even when IF NOT EXISTS makes it a no-op)
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM information_schema.columns
                   WHERE table_name = 'symbols' AND column_name = 'embed_model') THEN
        ALTER TABLE symbols ADD COLUMN embed_model text;
    END IF;
END $$;
-- lean_tsv: for class symbols only, the search text WITHOUT the concatenated member signatures
-- (path, qualname, header, docstring; see lean_class_text). `tsv` is left as it is so the bm25
-- baseline stays reproducible; bm25v2 scores classes on this. NULL for other kinds, and for class
-- rows indexed before the column existed until backfill_lean_tsv fills them. Adding a nullable
-- column is a catalog-only change: no table rewrite, no re-index.
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM information_schema.columns
                   WHERE table_name = 'symbols' AND column_name = 'lean_tsv') THEN
        ALTER TABLE symbols ADD COLUMN lean_tsv tsvector;
    END IF;
END $$;
CREATE INDEX IF NOT EXISTS symbols_fv   ON symbols (file_version_id);
CREATE INDEX IF NOT EXISTS symbols_qual ON symbols (qualname);
CREATE INDEX IF NOT EXISTS symbols_name ON symbols (name);
CREATE INDEX IF NOT EXISTS symbols_tsv  ON symbols USING gin (tsv);

CREATE TABLE IF NOT EXISTS edges (
    file_version_id bigint NOT NULL REFERENCES file_versions(id) ON DELETE CASCADE,
    src          text NOT NULL,
    kind         text NOT NULL,
    dst_name     text NOT NULL,
    dst_qualname text
);
CREATE INDEX IF NOT EXISTS edges_fv    ON edges (file_version_id);
CREATE INDEX IF NOT EXISTS edges_src   ON edges (src);
CREATE INDEX IF NOT EXISTS edges_dstq  ON edges (dst_qualname);
CREATE INDEX IF NOT EXISTS edges_dstn  ON edges (dst_name);
"""


def dsn() -> str:
    return os.environ.get("REPOSCOPE_DB", DEFAULT_DSN)


@contextmanager
def connect(url: str | None = None) -> Iterator[psycopg.Connection]:
    with psycopg.connect(url or dsn(), autocommit=False) as conn:
        yield conn


_SCHEMA_LOCK = 0x7265706F  # arbitrary app-wide key ("repo")


def init_schema(conn: psycopg.Connection) -> None:
    # Serialise schema DDL: two indexers running CREATE INDEX IF NOT EXISTS at once deadlock.
    # The transaction-scoped advisory lock is released by the commit below.
    conn.execute("SELECT pg_advisory_xact_lock(%s)", (_SCHEMA_LOCK,))
    conn.execute(SCHEMA)
    conn.commit()


def repo_id(conn: psycopg.Connection, name: str) -> int:
    row = conn.execute(
        "INSERT INTO repos (name) VALUES (%s) ON CONFLICT (name) DO UPDATE SET name = EXCLUDED.name "
        "RETURNING id", (name,)).fetchone()
    assert row is not None
    return int(row[0])


def snapshot_id(conn: psycopg.Connection, repo: int, commit: str) -> int | None:
    row = conn.execute("SELECT id FROM snapshots WHERE repo_id = %s AND commit_sha = %s",
                       (repo, commit)).fetchone()
    return int(row[0]) if row else None


def known_versions(conn: psycopg.Connection, repo: int,
                   keys: Iterable[tuple[str, str]]) -> dict[tuple[str, str], int]:
    """(path, blob_sha) -> file_version id, for the keys already parsed."""
    keys = list(keys)
    if not keys:
        return {}
    paths = [k[0] for k in keys]
    blobs = [k[1] for k in keys]
    rows = conn.execute(
        "SELECT fv.path, fv.blob_sha, fv.id FROM file_versions fv "
        "JOIN unnest(%s::text[], %s::text[]) AS k(path, blob) ON fv.path = k.path AND fv.blob_sha = k.blob "
        "WHERE fv.repo_id = %s", (paths, blobs, repo)).fetchall()
    return {(r[0], r[1]): int(r[2]) for r in rows}


def insert_file_version(conn: psycopg.Connection, repo: int, blob_sha: str, pf: ParsedFile) -> int:
    row = conn.execute(
        "INSERT INTO file_versions (repo_id, path, blob_sha, module, parse_error) VALUES (%s,%s,%s,%s,%s) "
        "RETURNING id", (repo, pf.path, blob_sha, pf.module, pf.error)).fetchone()
    assert row is not None
    fv = int(row[0])
    with conn.cursor() as cur:
        with cur.copy("COPY symbols (file_version_id, qualname, name, kind, parent, start_line, end_line, "
                      "signature, docstring, source, search) FROM STDIN") as cp:
            for s in pf.symbols:
                cp.write_row((fv, s.qualname, s.name, s.kind, s.parent, s.start_line, s.end_line,
                              _clean(s.signature), _clean(s.docstring), _clean(s.source),
                              _clean(search_text(pf.path, s.qualname, s.signature, s.docstring, s.source))))
        with cur.copy("COPY edges (file_version_id, src, kind, dst_name, dst_qualname) FROM STDIN") as cp:
            for e in pf.edges:
                cp.write_row((fv, e.src, e.kind, e.dst_name, e.dst_qualname))
    classes = [s for s in pf.symbols if s.kind == "class"]
    if classes:
        conn.execute(
            "UPDATE symbols s SET lean_tsv = to_tsvector('simple', x.txt) "
            "FROM unnest(%s::text[], %s::int[], %s::text[]) AS x(qualname, start_line, txt) "
            "WHERE s.file_version_id = %s AND s.kind = 'class' "
            "AND s.qualname = x.qualname AND s.start_line = x.start_line",
            ([s.qualname for s in classes], [s.start_line for s in classes],
             [lean_class_text(pf.path, s.qualname, s.signature, s.docstring) for s in classes], fv))
    return fv


def lean_class_text(path: str, qualname: str, signature: str, docstring: str) -> str:
    """Class search text without member signatures (members are indexed as their own symbols)."""
    return _clean(search_text(path, qualname, signature, docstring))


def backfill_lean_tsv(conn: psycopg.Connection, snapshot_id: int | None = None) -> int:
    """Fill lean_tsv for class rows indexed before the column existed; returns rows updated.

    Restricted to one snapshot when ``snapshot_id`` is given (cheap enough to call before a query).
    Idempotent. Does not commit: the caller decides when.
    """
    scope = ("JOIN snapshot_files sf ON sf.file_version_id = s.file_version_id AND sf.snapshot_id = %s"
             if snapshot_id is not None else "")
    rows = conn.execute(
        f"SELECT DISTINCT s.id, fv.path, s.qualname, s.signature, s.docstring FROM symbols s "
        f"JOIN file_versions fv ON fv.id = s.file_version_id {scope} "
        f"WHERE s.kind = 'class' AND s.lean_tsv IS NULL",
        (snapshot_id,) if snapshot_id is not None else ()).fetchall()
    if not rows:
        return 0
    with conn.cursor() as cur:
        cur.execute("CREATE TEMP TABLE IF NOT EXISTS _lean (id bigint PRIMARY KEY, txt text) "
                    "ON COMMIT DELETE ROWS")
        with cur.copy("COPY _lean (id, txt) FROM STDIN") as cp:
            for sid, path, qualname, signature, docstring in rows:
                cp.write_row((sid, lean_class_text(path, qualname, signature, docstring)))
        cur.execute("UPDATE symbols s SET lean_tsv = to_tsvector('simple', l.txt) FROM _lean l "
                    "WHERE s.id = l.id")
        cur.execute("DELETE FROM _lean")  # in case the caller keeps the transaction open
    return len(rows)


def _clean(s: str) -> str:
    return s.replace("\x00", "")  # Postgres text cannot hold NUL bytes


def create_snapshot(conn: psycopg.Connection, repo: int, commit: str,
                    files: dict[str, int]) -> int:
    row = conn.execute("INSERT INTO snapshots (repo_id, commit_sha) VALUES (%s, %s) RETURNING id",
                       (repo, commit)).fetchone()
    assert row is not None
    snap = int(row[0])
    with conn.cursor() as cur, cur.copy(
            "COPY snapshot_files (snapshot_id, path, file_version_id) FROM STDIN") as cp:
        for path, fv in files.items():
            cp.write_row((snap, path, fv))
    return snap


# ---- queries --------------------------------------------------------------------------------
@dataclass(frozen=True)
class Hit:
    qualname: str
    kind: str
    path: str
    start_line: int
    end_line: int
    signature: str
    score: float


def latest_snapshot(conn: psycopg.Connection, repo: str) -> int:
    row = conn.execute(
        "SELECT s.id FROM snapshots s JOIN repos r ON r.id = s.repo_id WHERE r.name = %s "
        "ORDER BY s.created_at DESC LIMIT 1", (repo,)).fetchone()
    if row is None:
        raise LookupError(f"no snapshot for repo {repo!r}; run `reposcope index` first")
    return int(row[0])


def search(conn: psycopg.Connection, snap: int, query: str, limit: int = 10) -> list[Hit]:
    """BM25-style keyword search (Postgres ts_rank_cd) over symbols in one snapshot."""
    terms = sorted({t for t in _TERM.findall(search_text(query).lower()) if t not in _STOP})
    if not terms:
        return []
    rows = conn.execute(
        """
        SELECT s.qualname, s.kind, sf.path, s.start_line, s.end_line, s.signature,
               ts_rank_cd(s.tsv, q, 32) AS score
        FROM snapshot_files sf
        JOIN symbols s ON s.file_version_id = sf.file_version_id,
             to_tsquery('simple', %s) AS q
        WHERE sf.snapshot_id = %s AND s.tsv @@ q
        ORDER BY score DESC
        LIMIT %s
        """, (" | ".join(terms), snap, limit)).fetchall()
    return [Hit(*r) for r in rows]


_TERM = re.compile(r"[a-z0-9]+")
# issue text is prose; very common words match everything and drown the ranking
_STOP = frozenset(
    "a an and are as at be but by can do does for from has have i if in is it its not of on or "
    "should so that the then there this to was we when which will with you".split()
)


@dataclass(frozen=True)
class Neighbor:
    qualname: str
    path: str
    kind: str              # edge kind: calls | inherits | imports
    resolution: str        # exact | by-name (ambiguous bare-name match)


def callees(conn: psycopg.Connection, snap: int, qualname: str, limit: int = 50) -> list[Neighbor]:
    rows = conn.execute(
        """
        WITH out AS (
            SELECT DISTINCT e.kind, e.dst_name, e.dst_qualname
            FROM snapshot_files sf JOIN edges e ON e.file_version_id = sf.file_version_id
            WHERE sf.snapshot_id = %(snap)s AND e.src = %(q)s AND e.kind <> 'imports'
        ), syms AS (
            SELECT s.qualname, s.name, sf.path
            FROM snapshot_files sf JOIN symbols s ON s.file_version_id = sf.file_version_id
            WHERE sf.snapshot_id = %(snap)s
        )
        SELECT syms.qualname, syms.path, out.kind, 'exact'
        FROM out JOIN syms ON syms.qualname = out.dst_qualname
        UNION ALL
        SELECT syms.qualname, syms.path, out.kind, 'by-name'
        FROM out JOIN syms ON syms.name = out.dst_name
        WHERE NOT EXISTS (SELECT 1 FROM syms s2 WHERE s2.qualname = out.dst_qualname)
        LIMIT %(lim)s
        """, {"snap": snap, "q": qualname, "lim": limit}).fetchall()
    return [Neighbor(*r) for r in rows]


def callers(conn: psycopg.Connection, snap: int, qualname: str, limit: int = 50) -> list[Neighbor]:
    name = qualname.rsplit(".", 1)[-1]
    rows = conn.execute(
        """
        SELECT DISTINCT e.src, sf.path, e.kind,
               CASE WHEN e.dst_qualname = %(q)s THEN 'exact' ELSE 'by-name' END
        FROM snapshot_files sf JOIN edges e ON e.file_version_id = sf.file_version_id
        WHERE sf.snapshot_id = %(snap)s AND e.kind <> 'imports'
          AND (e.dst_qualname = %(q)s OR (e.dst_qualname IS NULL AND e.dst_name = %(n)s))
        LIMIT %(lim)s
        """, {"snap": snap, "q": qualname, "n": name, "lim": limit}).fetchall()
    return [Neighbor(*r) for r in rows]


def stats(conn: psycopg.Connection) -> list[tuple[str, int, int, int, int]]:
    """Per repo: snapshots, distinct file versions, symbols, edges."""
    return [(str(r[0]), int(r[1]), int(r[2]), int(r[3]), int(r[4])) for r in conn.execute(
        """
        SELECT r.name,
               (SELECT count(*) FROM snapshots s WHERE s.repo_id = r.id),
               (SELECT count(*) FROM file_versions f WHERE f.repo_id = r.id),
               (SELECT count(*) FROM symbols y JOIN file_versions f ON f.id = y.file_version_id
                 WHERE f.repo_id = r.id),
               (SELECT count(*) FROM edges e JOIN file_versions f ON f.id = e.file_version_id
                 WHERE f.repo_id = r.id)
        FROM repos r ORDER BY r.name
        """).fetchall()]
