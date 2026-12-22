"""Hybrid retriever: Reciprocal Rank Fusion (RRF) of the lexical and dense rankings.

score(d) = sum over retrievers r of 1 / (RRF_K + rank_r(d)), rank 1-based; missing from r adds 0.

RRF uses ranks only, so it needs no calibration between ts_rank_cd scores (unbounded, length
normalised) and cosine similarities (0..1). RRF_K = 60 is the constant from Cormack, Clarke &
Buettcher (SIGIR 2009) and the default in Elasticsearch / OpenSearch / Vespa hybrid search: large
enough that rank 1 vs rank 2 in a single list is not decisive, so agreement between lists wins.
"""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace

import psycopg

from .base import RankedSymbol, Retriever, register
from .bm25 import BM25Retriever
from .bm25v2 import VARIANTS, BM25V2Retriever
from .dense import DenseRetriever

RRF_K = 60
CANDIDATES = 100   # depth taken from each input ranking


def rrf_fuse(rankings: Sequence[Sequence[RankedSymbol]], k: int = 50,
             rrf_k: int = RRF_K) -> list[RankedSymbol]:
    """Fuse ranked lists; symbols are identified by (path, qualname). Ties: best single rank, then name."""
    score: dict[tuple[str, str], float] = {}
    best_rank: dict[tuple[str, str], int] = {}
    first: dict[tuple[str, str], RankedSymbol] = {}
    for ranking in rankings:
        seen: set[tuple[str, str]] = set()
        for rank, sym in enumerate(ranking, start=1):
            key = (sym.path, sym.qualname)
            if key in seen:          # a list repeating a symbol must not vote twice
                continue
            seen.add(key)
            score[key] = score.get(key, 0.0) + 1.0 / (rrf_k + rank)
            best_rank[key] = min(best_rank.get(key, rank), rank)
            first.setdefault(key, sym)
    order = sorted(score, key=lambda key: (-score[key], best_rank[key], key))
    return [replace(first[key], score=score[key]) for key in order[:k]]


class HybridRetriever:
    name = "hybrid"

    def __init__(self, retrievers: Sequence[Retriever] | None = None,
                 candidates: int = CANDIDATES, rrf_k: int = RRF_K, name: str = "hybrid") -> None:
        self.name = name
        self.retrievers: list[Retriever] = (list(retrievers) if retrievers is not None
                                            else [BM25Retriever(), DenseRetriever()])
        self.candidates = candidates
        self.rrf_k = rrf_k

    def retrieve(self, conn: psycopg.Connection, snapshot_id: int, query: str,
                 k: int = 50) -> list[RankedSymbol]:
        depth = max(self.candidates, k)
        rankings = [r.retrieve(conn, snapshot_id, query, k=depth) for r in self.retrievers]
        return rrf_fuse(rankings, k=k, rrf_k=self.rrf_k)


@register("hybrid")
def _hybrid() -> Retriever:
    return HybridRetriever()


@register("hybridv2")
def _hybridv2() -> Retriever:
    """RRF(bm25v2, dense): the baseline hybrid with the improved lexical side."""
    return HybridRetriever([BM25V2Retriever(VARIANTS["bm25v2"], "bm25v2"), DenseRetriever()],
                           name="hybridv2")


@register("hybridv2-notests")
def _hybridv2_notests() -> Retriever:
    """RRF(bm25v2-notests, dense-notests): both sides drop test files (filters.py)."""
    return HybridRetriever([BM25V2Retriever(VARIANTS["bm25v2-notests"], "bm25v2-notests"),
                            DenseRetriever(exclude_tests=True)], name="hybridv2-notests")
