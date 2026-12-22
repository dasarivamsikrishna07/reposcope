"""Run the SWE-bench Lite localization eval.

    python scripts/run_eval.py --retrievers bm25 --repos flask,requests,pytest,django
    python scripts/run_eval.py --retrievers bm25,dense,hybrid --limit 5 --run-id smoke
    python scripts/run_eval.py --retrievers bm25 --run-id bm25-baseline   # resumes if it exists
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from reposcope.eval.runner import run


def _csv(s: str) -> list[str]:
    return [x.strip() for x in s.split(",") if x.strip()]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--retrievers", type=_csv, default=["bm25"], help="comma list, e.g. bm25,dense,hybrid")
    ap.add_argument("--repos", type=_csv, default=None,
                    help="comma list of repo names or owner/name (default: all SWE-bench Lite repos)")
    ap.add_argument("--limit", type=int, default=None, help="max instances per repo")
    ap.add_argument("-k", type=int, default=50, help="symbols requested from each retriever")
    ap.add_argument("--run-id", default=None, help="output folder name under results/; reuse to resume")
    ap.add_argument("--results-dir", type=Path, default=None)
    ap.add_argument("--repos-dir", type=Path, default=None, help="where clones live (default data/repos)")
    args = ap.parse_args(argv)

    out = run(args.retrievers, repos=args.repos, limit=args.limit, k=args.k, run_id=args.run_id,
              results_dir=args.results_dir, repos_dir=args.repos_dir)
    summary = json.loads((out / "summary.json").read_text(encoding="utf-8"))
    print((out / "summary.md").read_text(encoding="utf-8"))
    print(f"wrote {out} ({sum(a['overall']['n'] for a in summary['retrievers'].values())} records)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
