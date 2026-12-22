"""SWE-bench Lite localization eval: index each base commit, run retrievers, score against gold.

Output layout (``results/<run_id>/``):

* ``instances.jsonl`` - one record per (instance, retriever), appended as it finishes. Re-running with
  the same ``run_id`` skips pairs already present (resume).
* ``summary.json``    - ``aggregate()`` per retriever plus indexing and latency totals.
* ``summary.md``      - the same numbers as markdown tables.

Indexing is done once per instance (shared by all retrievers) and timed separately from retrieval.
Instances are processed in a fixed order - repo, then ``created_at``, then id - so consecutive base
commits are close in history and the content-addressed index re-parses only the files that changed.
"""
from __future__ import annotations

import importlib
import json
import time
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import Any

import psycopg

from .. import store
from ..bench import swebench
from ..bench.swebench import Instance, Symbol
from ..indexer import IndexReport, index_commit
from ..retrieval import REGISTRY, files_from_symbols
from .metrics import DEFAULT_KS, Result, aggregate

TOP_N = 20  # ranked items kept per record; MRR in the summary is therefore MRR@20
OPTIONAL_RETRIEVERS = ("reposcope.retrieval.dense", "reposcope.retrieval.hybrid")
PROJECT_ROOT = Path(__file__).resolve().parents[3]


def load_optional_retrievers() -> None:
    """Import retriever modules that may not exist yet so they add themselves to REGISTRY."""
    for mod in OPTIONAL_RETRIEVERS:
        try:
            importlib.import_module(mod)
        except ModuleNotFoundError as exc:
            if exc.name != mod:  # the module exists but one of its dependencies is missing
                raise


def default_results_dir() -> Path:
    return PROJECT_ROOT / "results"


def default_repos_dir() -> Path:
    return swebench.data_dir() / "repos"


def repo_dir(repos_dir: Path, repo: str) -> Path:
    """``django/django`` -> ``<repos_dir>/django``."""
    return repos_dir / repo.rsplit("/", 1)[-1]


def _matches(repo: str, wanted: Sequence[str]) -> bool:
    short = repo.rsplit("/", 1)[-1]
    return repo in wanted or short in wanted


def select_instances(repos: Sequence[str] | None = None, limit: int | None = None) -> list[Instance]:
    """Deterministic instance list; ``repos`` accepts ``owner/name`` or just ``name``.

    ``limit`` applies per repo, so ``--limit 2`` gives two instances of every selected repo.
    """
    items = swebench.load_instances()
    if repos:
        items = [i for i in items if _matches(i.repo, repos)]
    items.sort(key=lambda i: (i.repo, i.created_at, i.instance_id))
    if limit is None:
        return items
    out: list[Instance] = []
    per_repo: dict[str, int] = {}
    for i in items:
        if per_repo.get(i.repo, 0) < limit:
            per_repo[i.repo] = per_repo.get(i.repo, 0) + 1
            out.append(i)
    return out


def snapshot_symbols(conn: psycopg.Connection, snapshot_id: int, path: str) -> list[Symbol]:
    """(qualname, start_line, end_line) of every symbol in ``path`` at the snapshot."""
    rows = conn.execute(
        "SELECT s.qualname, s.start_line, s.end_line FROM snapshot_files sf "
        "JOIN symbols s ON s.file_version_id = sf.file_version_id "
        "WHERE sf.snapshot_id = %s AND sf.path = %s ORDER BY s.start_line, s.qualname",
        (snapshot_id, path)).fetchall()
    return [(str(r[0]), int(r[1]), int(r[2])) for r in rows]


def snapshot_file_count(conn: psycopg.Connection, snapshot_id: int) -> int:
    row = conn.execute("SELECT count(*) FROM snapshot_files WHERE snapshot_id = %s",
                       (snapshot_id,)).fetchone()
    return int(row[0]) if row else 0


@dataclass(frozen=True)
class IndexStats:
    snapshot_id: int
    commit: str
    files: int
    parsed: int
    reused: int
    already_indexed: bool
    seconds: float

    @classmethod
    def from_report(cls, conn: psycopg.Connection, rep: IndexReport) -> IndexStats:
        files = snapshot_file_count(conn, rep.snapshot_id) if rep.already_indexed else rep.files
        return cls(rep.snapshot_id, rep.commit, files, rep.parsed, rep.reused, rep.already_indexed,
                   round(rep.seconds, 4))

    def as_dict(self) -> dict[str, Any]:
        return {"snapshot_id": self.snapshot_id, "commit": self.commit, "files": self.files,
                "parsed": self.parsed, "reused": self.reused, "already_indexed": self.already_indexed,
                "seconds": self.seconds}


def _read_records(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    out: list[dict[str, Any]] = []
    with path.open(encoding="utf-8") as fh:
        for line in fh:
            if line.strip():
                try:
                    out.append(json.loads(line))
                except json.JSONDecodeError:  # a torn last line from an interrupted run
                    continue
    return out


def _to_result(rec: dict[str, Any]) -> Result:
    return Result(
        instance_id=rec["instance_id"], repo=rec["repo"],
        ranked_files=list(rec["ranked_files"]), ranked_functions=list(rec["ranked_functions"]),
        gold_files=frozenset(rec["gold"]["files"]), gold_functions=frozenset(rec["gold"]["functions"]),
        latency_s=float(rec["latency_s"]),
    )


def _indexing_totals(records: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Per repo, counting each instance once (its first record carries the real index work)."""
    first: dict[str, dict[str, Any]] = {}
    for rec in records:
        first.setdefault(rec["instance_id"], rec)
    totals: dict[str, dict[str, Any]] = {}
    for rec in sorted(first.values(), key=lambda r: (r["repo"], r["instance_id"])):
        ix = rec["index"]
        t = totals.setdefault(rec["repo"], {"instances": 0, "new_snapshots": 0, "cached_snapshots": 0,
                                            "files_in_snapshots": 0, "parsed": 0, "reused": 0,
                                            "index_seconds": 0.0})
        t["instances"] += 1
        t["cached_snapshots" if ix["already_indexed"] else "new_snapshots"] += 1
        t["files_in_snapshots"] += ix["files"]
        t["parsed"] += ix["parsed"]
        t["reused"] += ix["reused"]
        t["index_seconds"] += ix["seconds"]
    for t in totals.values():
        done = t["parsed"] + t["reused"]
        t["reuse_ratio"] = t["reused"] / done if done else 0.0
        t["index_seconds"] = round(t["index_seconds"], 3)
    return totals


def summarize(records: list[dict[str, Any]], ks: Sequence[int] = DEFAULT_KS) -> dict[str, Any]:
    by_ret: dict[str, list[Result]] = {}
    for rec in sorted(records, key=lambda r: (r["retriever"], r["repo"], r["instance_id"])):
        by_ret.setdefault(rec["retriever"], []).append(_to_result(rec))
    return {
        "top_n_kept": TOP_N,
        "ks": list(ks),
        "retrievers": {name: aggregate(rs, ks) for name, rs in by_ret.items()},
        "indexing": _indexing_totals(records),
    }


def _pct(x: Any) -> str:
    return f"{100 * float(x):.1f}" if isinstance(x, int | float) else "-"


def render_markdown(summary: dict[str, Any], run_id: str) -> str:
    ks = summary["ks"]
    head = (["retriever", "scope", "n"] + [f"file Acc@{k}" for k in ks] + ["file MRR"]
            + [f"func Acc@{k}" for k in ks if k >= 5] + ["func n", "latency ms", "p95 ms"])
    lines = [f"# RepoScope eval `{run_id}`", "",
             "Acc@k = any gold item in top-k (Agentless/LocAgent convention), in %. "
             f"MRR is computed over the top {summary['top_n_kept']} kept items.", "",
             "| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    for name, agg in summary["retrievers"].items():
        scopes = [("**overall**", agg["overall"])] + list(agg["per_repo"].items())
        for scope, s in scopes:
            f, fn = s["file"], s["function"]
            row = ([name, scope, str(s["n"])] + [_pct(f.get(f"acc@{k}")) for k in ks]
                   + [f"{float(f.get('mrr', 0.0)):.3f}"]
                   + [_pct(fn.get(f"acc@{k}")) for k in ks if k >= 5]
                   + [str(int(fn["n"])), f"{1000 * float(s['latency_s_mean']):.1f}",
                      f"{1000 * float(s.get('latency_s_p95', 0.0)):.1f}"])
            lines.append("| " + " | ".join(row) + " |")
    lines += ["", "## Indexing (each instance's base commit, content-addressed)", "",
              "| repo | instances | new snapshots | files in snapshots | parsed | reused | reuse % "
              "| index s |",
              "|---|---|---|---|---|---|---|---|"]
    for repo, t in summary["indexing"].items():
        lines.append(f"| {repo} | {t['instances']} | {t['new_snapshots']} | {t['files_in_snapshots']} | "
                     f"{t['parsed']} | {t['reused']} | {_pct(t['reuse_ratio'])} | {t['index_seconds']} |")
    return "\n".join(lines) + "\n"


def rebuild_summary(out_dir: Path, ks: Sequence[int] = DEFAULT_KS) -> dict[str, Any]:
    """Recompute summary.json / summary.md of an existing run from its instances.jsonl."""
    return _write_summary(out_dir, out_dir.name, _read_records(out_dir / "instances.jsonl"), ks)


def _write_summary(out_dir: Path, run_id: str, records: list[dict[str, Any]],
                   ks: Sequence[int]) -> dict[str, Any]:
    summary = summarize(records, ks)
    summary = {"run_id": run_id, **summary}
    # newline="\n": committed result files stay LF on Windows too
    (out_dir / "summary.json").write_text(json.dumps(summary, indent=2, sort_keys=False) + "\n",
                                          encoding="utf-8", newline="\n")
    (out_dir / "summary.md").write_text(render_markdown(summary, run_id), encoding="utf-8", newline="\n")
    return summary


def _index_with_retry(conn: psycopg.Connection, path: Path, commit: str, name: str,
                      attempts: int = 6) -> IndexReport:
    """index_commit runs schema DDL every call; other processes doing the same can deadlock us."""
    for attempt in range(attempts):
        try:
            return index_commit(conn, path, commit, name)
        except (psycopg.errors.DeadlockDetected, psycopg.errors.SerializationFailure):
            conn.rollback()
            if attempt == attempts - 1:
                raise
            time.sleep(2 ** attempt)
    raise AssertionError("unreachable")


def run(retriever_names: Sequence[str], repos: Sequence[str] | None = None, limit: int | None = None,
        k: int = 50, *, run_id: str | None = None, results_dir: Path | None = None,
        repos_dir: Path | None = None, dsn: str | None = None, ks: Sequence[int] = DEFAULT_KS,
        log: bool = True) -> Path:
    """Run the eval; returns ``results/<run_id>``. Same ``run_id`` again = resume."""
    load_optional_retrievers()
    unknown = [n for n in retriever_names if n not in REGISTRY]
    if unknown:
        raise KeyError(f"unknown retriever(s) {unknown}; registered: {sorted(REGISTRY)}")
    retrievers = [(n, REGISTRY[n]()) for n in retriever_names]

    run_id = run_id or "-".join(retriever_names) + "-" + datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    out_dir = (results_dir or default_results_dir()) / run_id
    out_dir.mkdir(parents=True, exist_ok=True)
    jsonl = out_dir / "instances.jsonl"
    records = _read_records(jsonl)
    done = {(r["instance_id"], r["retriever"]) for r in records}
    repos_dir = repos_dir or default_repos_dir()

    instances = select_instances(repos, limit)
    with psycopg.connect(dsn or store.dsn()) as conn, jsonl.open("a", encoding="utf-8", newline="\n") as fh:
        for n, inst in enumerate(instances, 1):
            todo = [(name, r) for name, r in retrievers if (inst.instance_id, name) not in done]
            if not todo:
                continue
            rep = _index_with_retry(conn, repo_dir(repos_dir, inst.repo), inst.base_commit, inst.repo)
            ix = IndexStats.from_report(conn, rep)
            gold = swebench.gold_locations(inst.patch, partial(snapshot_symbols, conn, ix.snapshot_id))
            conn.commit()
            for name, retriever in todo:
                t0 = time.perf_counter()
                syms = retriever.retrieve(conn, ix.snapshot_id, inst.problem_statement, k)
                files = files_from_symbols(syms)
                latency = time.perf_counter() - t0
                conn.commit()
                funcs = list(dict.fromkeys(f"{s.path}::{s.qualname}" for s in syms))
                rec: dict[str, Any] = {
                    "instance_id": inst.instance_id, "repo": inst.repo, "retriever": name,
                    "ranked_files": files[:TOP_N], "ranked_functions": funcs[:TOP_N],
                    "gold": {"files": sorted(gold.files), "functions": sorted(gold.functions)},
                    "latency_s": round(latency, 5), "n_symbols": len(syms), "k": k,
                    "index": ix.as_dict(),
                }
                fh.write(json.dumps(rec) + "\n")
                fh.flush()
                records.append(rec)
                if log:
                    hit = any(f in gold.files for f in files[:5])
                    print(f"[{n}/{len(instances)}] {inst.instance_id} {name}: "
                          f"index {ix.seconds:.2f}s (parsed {ix.parsed}, reused {ix.reused}) "
                          f"retrieve {latency * 1000:.0f}ms file@5={'hit' if hit else 'miss'}",
                          flush=True)
                # the first retriever's record carries this instance's index work; later ones reuse it
                ix = IndexStats(ix.snapshot_id, ix.commit, ix.files, 0, 0, True, 0.0)

    _write_summary(out_dir, run_id, records, ks)
    return out_dir
