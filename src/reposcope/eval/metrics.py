"""Ranking metrics for code localization.

Conventions:

* ``acc_at_k`` = 1.0 if ANY gold item appears in the top-k. This matches the "file-level
  accuracy" / Acc@k reported by Agentless and LocAgent.
* ``all_at_k`` = 1.0 only if ALL gold items appear in the top-k (stricter; useful for
  multi-file patches).
* Rankings are de-duplicated (first occurrence wins) before scoring.
* An empty gold set scores 0.0 everywhere; :func:`aggregate` excludes such instances from
  that level's means and reports how many were scored (``n``).
"""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from statistics import fmean
from typing import Any

DEFAULT_KS: tuple[int, ...] = (1, 3, 5, 10)


@dataclass(frozen=True)
class Result:
    """One instance's ranked prediction plus gold and cost accounting."""

    instance_id: str
    repo: str
    ranked_files: list[str]
    ranked_functions: list[str]
    gold_files: frozenset[str]
    gold_functions: frozenset[str]
    cost_usd: float = 0.0
    latency_s: float = 0.0
    tokens: int = 0
    meta: dict[str, Any] = field(default_factory=dict)


def _top(ranked: Sequence[str], k: int) -> list[str]:
    if k <= 0:
        raise ValueError("k must be >= 1")
    seen: dict[str, None] = {}
    for item in ranked:
        if item not in seen:
            seen[item] = None
            if len(seen) == k:
                break
    return list(seen)


def acc_at_k(ranked: Sequence[str], gold: Iterable[str], k: int) -> float:
    """1.0 if any gold item is in the top-k (Agentless/LocAgent Acc@k), else 0.0."""
    g = set(gold)
    return 1.0 if g and g.intersection(_top(ranked, k)) else 0.0


def all_at_k(ranked: Sequence[str], gold: Iterable[str], k: int) -> float:
    """1.0 if every gold item is in the top-k, else 0.0."""
    g = set(gold)
    return 1.0 if g and g.issubset(_top(ranked, k)) else 0.0


def recall_at_k(ranked: Sequence[str], gold: Iterable[str], k: int) -> float:
    """Fraction of gold items found in the top-k."""
    g = set(gold)
    return len(g.intersection(_top(ranked, k))) / len(g) if g else 0.0


def mrr(ranked: Sequence[str], gold: Iterable[str]) -> float:
    """Reciprocal rank of the first gold item (0.0 if none is ranked)."""
    g = set(gold)
    if not g:
        return 0.0
    seen: set[str] = set()
    rank = 0
    for item in ranked:
        if item in seen:
            continue
        seen.add(item)
        rank += 1
        if item in g:
            return 1.0 / rank
    return 0.0


def _level(pairs: list[tuple[list[str], frozenset[str]]], ks: Sequence[int]) -> dict[str, float]:
    scored = [(r, g) for r, g in pairs if g]
    out: dict[str, float] = {"n": float(len(scored))}
    if not scored:
        return out
    for k in ks:
        out[f"acc@{k}"] = fmean(acc_at_k(r, g, k) for r, g in scored)
        out[f"all@{k}"] = fmean(all_at_k(r, g, k) for r, g in scored)
        out[f"recall@{k}"] = fmean(recall_at_k(r, g, k) for r, g in scored)
    out["mrr"] = fmean(mrr(r, g) for r, g in scored)
    return out


def percentile(values: Iterable[float], q: float) -> float:
    """Nearest-rank percentile (the smallest value with at least q% of values at or below it)."""
    xs = sorted(values)
    if not xs:
        return 0.0
    if not 0 < q <= 100:
        raise ValueError("q must be in (0, 100]")
    return xs[max(0, math.ceil(q / 100 * len(xs)) - 1)]


def _summarize(results: Sequence[Result], ks: Sequence[int]) -> dict[str, Any]:
    lat = [r.latency_s for r in results]
    return {
        "n": len(results),
        "file": _level([(r.ranked_files, r.gold_files) for r in results], ks),
        "function": _level([(r.ranked_functions, r.gold_functions) for r in results], ks),
        "cost_usd_total": sum(r.cost_usd for r in results),
        "cost_usd_mean": fmean(r.cost_usd for r in results) if results else 0.0,
        "latency_s_mean": fmean(lat) if results else 0.0,
        "latency_s_p50": percentile(lat, 50),
        "latency_s_p95": percentile(lat, 95),
        "latency_s_max": max(lat, default=0.0),
        "tokens_mean": fmean(r.tokens for r in results) if results else 0.0,
    }


def aggregate(results: Sequence[Result], ks: Sequence[int] = DEFAULT_KS) -> dict[str, Any]:
    """Mean metrics overall and per repo: ``{"overall": {...}, "per_repo": {repo: {...}}}``."""
    by_repo: dict[str, list[Result]] = defaultdict(list)
    for r in results:
        by_repo[r.repo].append(r)
    return {
        "overall": _summarize(results, ks),
        "per_repo": {repo: _summarize(rs, ks) for repo, rs in sorted(by_repo.items())},
    }
