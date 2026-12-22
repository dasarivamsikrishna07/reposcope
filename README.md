# RepoScope

Given a bug report, find the files and functions that need to change. RepoScope builds a code
graph of a Python repository (tree-sitter symbols plus import / call / inherit edges), retrieves
candidates with hybrid search, and is evaluated on SWE-bench Lite against the real fix commits.

> Status: week 2 of 5. The indexer, BM25 / dense / hybrid retrieval and the eval harness work; the lexical rows are measured on 140 instances and hybrid on a 26-instance subset. The agents are next. See [roadmap](#status--roadmap).

## Results

File localization on SWE-bench Lite. Ground truth is the set of files and functions touched by
each instance's gold patch. Each row says which instances it covers; rows over different instance
sets are not comparable with each other. The other 8 Lite repositories come next.

**All 140 Lite instances of django (114), pytest (17), requests (6) and flask (3):**

| Config | File Acc@1 | File Acc@5 | $/issue | p95 latency |
|---|---|---|---|---|
| BM25 baseline, `bm25` ([run](results/bm25-baseline/summary.md)) | 1.4% | 11.4% | $0 | 113.7 s |
| BM25 v2, `bm25v2` ([run](results/bm25v2/summary.md), [notes](results/bm25v2/notes.md)) | 37.9% | 65.0% | $0 | 5.3 s |
| BM25 v2 without test files, `bm25v2-notests` (same run) | 52.1% | 77.1% | $0 | 0.87 s |

**Subset: the 26 Lite instances of pytest (17), requests (6) and flask (3)** (dense embeddings for
django's 114 base commits are not computed yet; [why](results/hybrid-flask-requests-pytest/notes.md)):

| Config ([run](results/hybrid-flask-requests-pytest/summary.md)) | File Acc@1 | File Acc@5 | $/issue | p95 latency |
|---|---|---|---|---|
| BM25 baseline, `bm25` | 3.8% | 23.1% | $0 | 28.1 s |
| BM25 v2 without test files, `bm25v2-notests` | 42.3% | 76.9% | $0 | 0.33 s |
| dense without test files, `dense-notests` | 42.3% | 80.8% | $0 | 2.4 s |
| + embeddings (hybrid), `hybridv2-notests` = RRF(bm25v2-notests, dense-notests) | 46.2% | 84.6% | $0 | 2.3 s |

**Next rows** (TBD): + reranker, + graph exploration agent, + judge agent (full pipeline), and a
single agent with all tools (no pipeline). For reference, published Agentless (GPT-4o) reports 63%
file Acc@1 and 85% Acc@5 on all 300 Lite instances, a different and larger set.

"Without test files" is an explicit prior: SWE-bench gold patches never edit tests (true for every
Lite instance), so dropping test files is legitimate for this benchmark, and Agentless does it too.
It is always a separately named retriever, and the number with test files is published next to it.

**Incremental indexing** (django, measured 2026-12-22 on an i5-1235U laptop, Postgres in Docker):

| | Files parsed | Files reused | Symbols written | Time |
|---|---|---|---|---|
| Full index at `cf889381ff` | 2,922 | 0 | 46,294 | 100.7 s |
| Next index at `9dce456105` (20 commits later, 23 `.py` files changed) | 23 | 2,901 | 1,363 | 2.4 s |

Indexing the second commit took 2.4% of the full run (about 42× faster), because file versions are
content-addressed by git blob sha ([ADR 0002](docs/decisions/0002-content-addressed-index.md)).

**What fixed BM25** ([analysis](results/bm25v2/notes.md)): the baseline ranked with `ts_rank_cd`, which has no idf and no length normalisation, so precise identifiers from the issue weighed as much as "field" and giant symbols matched everything. Real Okapi BM25 alone takes Acc@5 from 11.4% to 57.9%; scoring classes without their member signatures, boosting the identifiers the issue names and a file-path field add 7 more points; excluding test files adds 12. One SQL pass over the snapshot replaced the wide OR query: p95 latency went from 113.7 s to 5.3 s with test files and 0.87 s without (on a laptop whose CPU another job kept at 100%). The p95 < 5 s goal is met only without test files. The remaining misses are mostly vocabulary gaps, which is what the dense and hybrid rows address.

Every RepoScope number in these tables is produced by an eval run in `scripts/` and copied
from its output, never typed by hand. Bad results get published too: each run's `notes.md` explains its misses (for example
[results/bm25v2/notes.md](results/bm25v2/notes.md)).

## Architecture

```
                 ┌──────────────── Indexer (offline, incremental) ────────────────┐
 git repo ─────▶ │ git ls-tree @ commit → new blobs only (content-addressed)      │
                 │ tree-sitter → symbols (module / class / function / method)     │
                 │ edges: imports, calls, inherits (resolved at query time)       │──▶ Postgres
                 │ chunks per symbol → embeddings + full-text (BM25)              │    pgvector + FTS
                 └────────────────────────────────────────────────────────────────┘    + graph tables
                                                                                            │
 issue text ──▶ planner ──▶ hybrid retrieval ──▶ reranker ──▶ graph explorer ──▶ judge ◀────┘
                (symbols,   (vector + BM25)      (local CPU)   (bounded hops)    (top-k files
                 errors)                                                          + reasons)
                                         budget guard: max tool calls / tokens per issue

 Served as: CLI · FastAPI · MCP server (search_code, get_symbol, callers_of, localize_issue)
```

## Quickstart

Requires Python 3.12 and Docker.

```bash
docker compose up -d                      # Postgres 16 + pgvector on localhost:5433
pip install -e ".[dev]"

git clone --no-checkout https://github.com/django/django data/repos/django   # no checkout needed
reposcope index data/repos/django --commit <sha>      # reads git objects directly
reposcope search django "bulk_create crashes when ignore_conflicts is set"   # --retriever bm25v2 (default)
reposcope callers django django.db.models.query.QuerySet.bulk_create
reposcope callees django django.db.models.query.QuerySet.bulk_create
reposcope stats
```

## How it works

**Indexer.** Each `.py` file is parsed with tree-sitter into symbols with line spans,
signatures and docstrings. Files are stored by git blob sha, and a commit is just a map from
path to file version, so indexing a new commit only parses files that changed. Files with
syntax errors are still indexed. ([ADR 0001](docs/decisions/0001-python-only-tree-sitter.md),
[ADR 0002](docs/decisions/0002-content-addressed-index.md))

**Graph.** Import, call and inherit edges are resolved statically inside each file (import
aliases, relative imports, `self.method`, forward references) and the rest is resolved by name
at query time within a snapshot. `reposcope callers` walks these edges.
([ADR 0003](docs/decisions/0003-edge-resolution.md))

**Retrieval.** Registered retrievers, each a row in the ablation table:

- `bm25`: the first baseline (Postgres `ts_rank_cd` over identifier-split text), kept unchanged so its row stays reproducible.
- `bm25v2`: Okapi BM25 computed in one SQL pass over the snapshot (idf inside the snapshot, length normalisation), classes scored without their member signatures, identifiers the issue names (backticks, snake/CamelCase, dotted names, calls, traceback frames, `.py` paths) boosted, plus a file-path field. Each change is a switch with its own registered variant (`bm25v2-plain`, `-lean`, `-ident`). ([ADR 0004](docs/decisions/0004-lexical-retrieval-v2.md))
- `-notests` variants (`bm25v2-notests`, `dense-notests`, `hybridv2-notests`) drop test files from the candidates. SWE-bench gold patches never edit tests, so this is a real prior, but it is a prior about the benchmark: it is always a separately named retriever and both numbers are published.
- `dense`: bge-small-en-v1.5 via ONNX Runtime, exact cosine over the snapshot, every vector tagged with the encoder that made it.
- `hybrid` / `hybridv2`: reciprocal-rank fusion (k=60) of `bm25` / `bm25v2` with `dense`.

A local cross-encoder reranker comes next. `reposcope search --retriever <name>` runs any of them.

**Evaluation.** `scripts/run_eval.py --retrievers bm25v2,bm25v2-notests` indexes each instance's base commit once (incrementally), runs every retriever, and writes per-instance JSONL plus a summary (accuracy, mean / p50 / p95 / max latency). Runs resume after interruption. `scripts/embed_snapshots.py` pre-computes embeddings for the same instance selection, so dense latency measures queries rather than first-time encoding.

**Agents** (coming in week 3). A LangGraph pipeline: a planner extracts symbols and error
messages from the issue, a graph explorer follows edges from the top hits, and a judge ranks
candidates with evidence. Per-issue budgets on tool calls and tokens; traces in Langfuse.

## Design decisions

- [0001: Python only for v1, parsed with tree-sitter](docs/decisions/0001-python-only-tree-sitter.md)
- [0002: Content-addressed index](docs/decisions/0002-content-addressed-index.md)
- [0003: Static, in-file edge resolution](docs/decisions/0003-edge-resolution.md)
- [0004: Lexical retrieval v2](docs/decisions/0004-lexical-retrieval-v2.md)

## Status / roadmap

| Week | Deliverable | Done when |
|---|---|---|
| 1 | Indexer: symbols, graph edges and chunks into Postgres; incremental re-index | indexes django at one commit; re-index after a diff takes under 10% of a full index |
| 2 | Retrieval baselines and eval harness on 100 SWE-bench Lite issues | first 3 rows of the results table filled |
| 3 | LangGraph agents (planner, graph explorer, judge), budgets, Langfuse tracing | full-pipeline row filled; cost per issue known |
| 4 | MCP server, FastAPI, CI eval gate, tests | usable from Claude Code / Cursor; CI blocks a change that drops Acc@5 by more than 3 points |
| 5 | Hugging Face Space demo, results, `FAILURES.md`, 2-minute video | a stranger can try it in 30 seconds |

## Development

```bash
ruff check .
mypy src                    # strict = true in pyproject.toml
pytest                      # tests marked `db` need REPOSCOPE_DB, e.g.
                            # postgresql://reposcope:reposcope@localhost:5433/reposcope
```

CI (GitHub Actions) runs the same three commands against a pgvector Postgres service.
