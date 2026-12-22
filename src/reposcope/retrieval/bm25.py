"""Keyword baseline: Postgres full-text ranking over identifier-split symbol text."""
from __future__ import annotations

import psycopg

from .. import store
from .base import RankedSymbol, Retriever, register


class BM25Retriever:
    """Not literally Okapi BM25: Postgres ts_rank_cd (cover density, length-normalised).

    Named bm25 because it plays the lexical-baseline role BM25 plays in the papers we compare to.
    """

    name = "bm25"

    def retrieve(self, conn: psycopg.Connection, snapshot_id: int, query: str,
                 k: int = 50) -> list[RankedSymbol]:
        return [RankedSymbol(h.qualname, h.path, h.kind, h.start_line, h.end_line, h.score)
                for h in store.search(conn, snapshot_id, query, limit=k)]


@register("bm25")
def _bm25() -> Retriever:
    return BM25Retriever()
