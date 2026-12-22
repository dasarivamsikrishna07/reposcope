"""Pre-compute dense embeddings for the base commits of an eval selection.

    python scripts/embed_snapshots.py --repos flask,requests,pytest --exclude-tests

The dense retriever embeds missing symbols lazily on its first query, which would put minutes of
encoding inside a measured query latency. Running this first keeps eval latency honest. Resumable:
embeddings are committed per chunk and only symbols without a current vector are encoded, so kill
it and run it again. Uses the same instance selection as scripts/run_eval.py (--repos, --limit).
"""
from __future__ import annotations

import argparse
import logging
import sys
import time

import psycopg

from reposcope import store
from reposcope.eval.runner import _index_with_retry, default_repos_dir, repo_dir, select_instances
from reposcope.retrieval import embed


def _csv(s: str) -> list[str]:
    return [x.strip() for x in s.split(",") if x.strip()]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--repos", type=_csv, default=None)
    ap.add_argument("--limit", type=int, default=None, help="max instances per repo")
    ap.add_argument("--exclude-tests", action="store_true",
                    help="skip symbols in test files (enough for the -notests retrievers)")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")

    instances = select_instances(args.repos, args.limit)
    t0 = time.perf_counter()
    total = 0
    with psycopg.connect(store.dsn()) as conn:
        for n, inst in enumerate(instances, 1):
            rep = _index_with_retry(conn, repo_dir(default_repos_dir(), inst.repo), inst.base_commit,
                                    inst.repo)
            conn.commit()
            r = embed.embed_snapshot(conn, rep.snapshot_id, exclude_tests=args.exclude_tests)
            total += r.embedded
            print(f"[{n}/{len(instances)}] {inst.instance_id} snapshot {rep.snapshot_id}: embedded "
                  f"{r.embedded} (already {r.already}) in {r.seconds:.0f}s; total {total} in "
                  f"{time.perf_counter() - t0:.0f}s", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
