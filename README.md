# RepoScope

Given a bug report, find the files and functions that need to change. RepoScope builds a code
graph of a Python repository (tree-sitter symbols plus import / call / inherit edges), retrieves
candidates with hybrid search, and is evaluated on SWE-bench Lite against the real fix commits.

> Status: week 2 of 5. The indexer, BM25 / dense / hybrid retrieval and the eval harness work; the first baseline is in. The agents are next. See [roadmap](#status--roadmap).

## Results

File and function localization on SWE-bench Lite. Ground truth is the set of files and
functions touched by each instance's gold patch. Current runs cover the 140 Lite instances from django, pytest, requests and flask; the other 8 repositories come next.

| Config | File Acc@1 | File Acc@5 | $/issue | p95 latency |
|---|---|---|---|---|
| BM25 only ([run](results/bm25-baseline/summary.md)) | 1.4% | 11.4% | $0 | 114 s |
| + embeddings (hybrid) | TBD | TBD | TBD | TBD |
| + reranker | TBD | TBD | TBD | TBD |
| + graph exploration agent | TBD | TBD | TBD | TBD |
| + judge agent (full pipeline) | TBD | TBD | TBD | TBD |
| single agent with all tools (no pipeline) | TBD | TBD | TBD | TBD |
| published: Agentless (GPT-4o) | 63% | 85% | n/a | n/a |

**Incremental indexing** (django, measured 2026-12-22 on an i5-1235U laptop, Postgres in Docker):

| | Files parsed | Files reused | Symbols written | Time |
|---|---|---|---|---|
| Full index at `cf889381ff` | 2,922 | 0 | 46,294 | 100.7 s |
| Next index at `9dce456105` (20 commits later, 23 `.py` files changed) | 23 | 2,901 | 1,363 | 2.4 s |

Indexing the second commit took 2.4% of the full run (about 42× faster), because file versions are
content-addressed by git blob sha ([ADR 0002](docs/decisions/0002-content-addressed-index.md)).

**Why BM25 is so weak here** ([analysis](results/bm25-baseline/notes.md)): class symbols include every member signature, so giant test classes match almost any issue, and 64% of django's top-10 files are tests (gold patches never touch tests). Dropping test paths after the fact lifts Acc@5 from 11.4% to about 27%. The latency is a known problem too: one wide OR query over the whole snapshot, measured while other jobs were writing to the same database. These are the first things the next rows fix.

Every RepoScope number in this table is produced by an eval run in `scripts/` and copied
from its output, never typed by hand. Bad results get published too, with explanations in
`FAILURES.md`.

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
reposcope search django "bulk_create crashes when ignore_conflicts is set"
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

**Retrieval.** Three registered retrievers: `bm25` (Postgres full-text search with identifier splitting), `dense` (bge-small-en-v1.5 via ONNX Runtime, exact cosine over the snapshot, every vector tagged with the encoder that made it), and `hybrid` (reciprocal-rank fusion, k=60). A local cross-encoder reranker comes next. Each step is a row in the ablation table.

**Evaluation.** `scripts/run_eval.py --retrievers bm25,dense,hybrid` indexes each instance's base commit once (incrementally), runs every retriever, and writes per-instance JSONL plus a summary. Runs resume after interruption.

**Agents** (coming in week 3). A LangGraph pipeline: a planner extracts symbols and error
messages from the issue, a graph explorer follows edges from the top hits, and a judge ranks
candidates with evidence. Per-issue budgets on tool calls and tokens; traces in Langfuse.

## Design decisions

- [0001: Python only for v1, parsed with tree-sitter](docs/decisions/0001-python-only-tree-sitter.md)
- [0002: Content-addressed index](docs/decisions/0002-content-addressed-index.md)
- [0003: Static, in-file edge resolution](docs/decisions/0003-edge-resolution.md)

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
mypy src
pytest                      # tests marked `db` need REPOSCOPE_DB, e.g.
                            # postgresql://reposcope:reposcope@localhost:5433/reposcope
```

CI (GitHub Actions) runs the same three commands against a pgvector Postgres service.
