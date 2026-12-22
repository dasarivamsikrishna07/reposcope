"""Dense retriever: bge-small query embedding, exact cosine search over one snapshot's symbols.

Why exact search and no HNSW index: the symbols table holds every file version of every repo, and a
query is restricted to one snapshot (join on snapshot_files). An HNSW index covers the whole table
and yields the globally nearest vectors; the snapshot filter is applied afterwards, so when one
snapshot is a few percent of the table most of the ef_search candidates are discarded and recall
collapses (pgvector 0.8's iterative scans soften this, at the cost of unpredictable latency and
still-approximate results). Exact search has recall 1.0 by construction, and is cheap at snapshot
scale. Measured on this laptop (i5-1235U, pgvector 0.8, machine under load): flask, ~1.7k symbols,
26 ms per query; 40k random 384-d vectors (django-sized), 170-300 ms, single-threaded scan. That
is the same order as encoding the query itself, so an ANN index is not worth its recall loss yet.
Revisit with a per-repo partial HNSW index if snapshots grow past ~100k symbols.
"""
from __future__ import annotations

import logging

import psycopg

from . import embed
from .base import RankedSymbol, Retriever, register
from .filters import TEST_PATH_PATTERN, not_test_sql

log = logging.getLogger(__name__)


class DenseRetriever:
    """Embeds missing symbols of the snapshot lazily on first use (`auto_embed=True`).

    Lazy embedding keeps the eval runner a one-liner across many SWE-bench snapshots: each new
    snapshot pays only for its changed file versions. Pass `auto_embed=False` to get a clear error
    instead (e.g. in a request path where a multi-minute first query is unacceptable).
    """

    name = "dense"

    def __init__(self, auto_embed: bool = True, exclude_tests: bool = False) -> None:
        self.auto_embed = auto_embed
        self.exclude_tests = exclude_tests   # filters.py; also limits what has to be embedded
        if exclude_tests:
            self.name = "dense-notests"
        self._ready: set[int] = set()

    def ensure_embedded(self, conn: psycopg.Connection, snapshot_id: int) -> None:
        if snapshot_id in self._ready:
            return
        missing, _ = embed.pending_count(conn, snapshot_id, self.exclude_tests)
        if missing:
            if not self.auto_embed:
                raise RuntimeError(f"snapshot {snapshot_id} has {missing} symbols without embeddings; "
                                   "run reposcope.retrieval.embed.embed_snapshot first")
            log.info("snapshot %d: embedding %d symbols before the first dense query",
                     snapshot_id, missing)
            embed.embed_snapshot(conn, snapshot_id, exclude_tests=self.exclude_tests)
        self._ready.add(snapshot_id)

    def retrieve(self, conn: psycopg.Connection, snapshot_id: int, query: str,
                 k: int = 50) -> list[RankedSymbol]:
        if not query.strip():
            return []
        self.ensure_embedded(conn, snapshot_id)
        qvec = embed.vector_literal(embed.encode_query(query))
        scope = f"AND {not_test_sql('sf.path')}" if self.exclude_tests else ""
        rows = conn.execute(
            f"""
            SELECT s.qualname, sf.path, s.kind, s.start_line, s.end_line,
                   1 - (s.embedding <=> %(q)s::vector) AS score
            FROM snapshot_files sf JOIN symbols s ON s.file_version_id = sf.file_version_id
            WHERE sf.snapshot_id = %(snap)s AND s.embed_model = %(tag)s {scope}
            ORDER BY s.embedding <=> %(q)s::vector
            LIMIT %(k)s
            """, {"q": qvec, "snap": snapshot_id, "k": k, "tag": embed.EMBED_TAG,
                  "test_rx": TEST_PATH_PATTERN}).fetchall()
        return [RankedSymbol(r[0], r[1], r[2], int(r[3]), int(r[4]), float(r[5])) for r in rows]


@register("dense")
def _dense() -> Retriever:
    return DenseRetriever()


@register("dense-notests")
def _dense_notests() -> Retriever:
    return DenseRetriever(exclude_tests=True)
