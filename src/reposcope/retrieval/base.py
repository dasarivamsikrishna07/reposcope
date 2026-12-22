"""The retriever contract shared by every retrieval method and the eval runner."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

import psycopg


@dataclass(frozen=True)
class RankedSymbol:
    qualname: str
    path: str
    kind: str
    start_line: int
    end_line: int
    score: float


class Retriever(Protocol):
    name: str

    def retrieve(self, conn: psycopg.Connection, snapshot_id: int, query: str,
                 k: int = 50) -> list[RankedSymbol]:
        """Top-k symbols for the query, best first."""
        ...


REGISTRY: dict[str, Callable[[], Retriever]] = {}


def register(name: str) -> Callable[[Callable[[], Retriever]], Callable[[], Retriever]]:
    def deco(factory: Callable[[], Retriever]) -> Callable[[], Retriever]:
        REGISTRY[name] = factory
        return factory
    return deco


def files_from_symbols(symbols: list[RankedSymbol]) -> list[str]:
    """File ranking = order of each file's best-ranked symbol (max-pooling).

    Kept deliberately simple; alternatives (sum of top-3, reciprocal-rank sum) are an ablation row,
    not a hidden default.
    """
    seen: dict[str, None] = {}
    for s in symbols:
        seen.setdefault(s.path, None)
    return list(seen)
