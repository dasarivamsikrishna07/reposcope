# bm25v2: notes

Run: `python scripts/run_eval.py --retrievers bm25v2-plain,bm25v2-lean,bm25v2-ident,bm25v2,bm25v2-notests,bm25v2-plain-notests --repos flask,requests,pytest,django --run-id bm25v2`

Same 140 SWE-bench Lite instances as `bm25-baseline` (django 114, pytest 17, requests 6, flask 3),
same k = 50, same gold. All numbers below are copied from `summary.json` unless marked *post-hoc*
(computed from `instances.jsonl`). Design: [ADR 0004](../../docs/decisions/0004-lexical-retrieval-v2.md),
code: `src/reposcope/retrieval/bm25v2.py`, `query.py`, `filters.py`.

## The ablation ladder (each row adds one change to the row above)

| retriever | change | file Acc@1 | @3 | @5 | @10 | MRR@20 | func Acc@5 | func Acc@10 | mean latency | p95 |
|---|---|---|---|---|---|---|---|---|---|---|
| `bm25` (baseline run) | ts_rank_cd, one wide OR | 1.4% | 5.0% | 11.4% | 25.0% | 0.071 | 2.9% | 8.6% | 31.1 s | 113.7 s |
| `bm25v2-plain` | Okapi BM25 (idf, length norm), one-pass SQL | 17.9% | 44.3% | 57.9% | 68.6% | 0.336 | 25.0% | 34.3% | 2.87 s | 5.86 s |
| `bm25v2-lean` | + classes scored without member signatures | 20.0% | 46.4% | 59.3% | 68.6% | 0.360 | 28.6% | 37.1% | 2.79 s | 6.12 s |
| `bm25v2-ident` | + issue identifiers: weight 2, exact-name bonus | 33.6% | 55.0% | 62.1% | 69.3% | 0.467 | 37.1% | 43.6% | 2.85 s | 6.46 s |
| **`bm25v2`** | + file-path field and mentioned paths | 37.9% | 57.1% | 65.0% | 73.6% | 0.503 | 41.4% | 47.9% | 2.53 s | 5.28 s |
| **`bm25v2-notests`** | + test files excluded (explicit prior) | 52.1% | 67.1% | 77.1% | 87.9% | 0.626 | 50.0% | 57.9% | 0.53 s | 0.87 s |
| `bm25v2-plain-notests` | plain BM25 + test files excluded | 35.0% | 62.1% | 70.0% | 76.4% | 0.499 | 35.0% | 47.1% | 0.42 s | 0.75 s |

(The `bm25` row comes from `results/bm25-baseline/summary.json`, rebuilt from its unchanged
`instances.jsonl` so it now carries p50/p95/max latency too; no metric changed.)

Per repo, `bm25v2-notests` file Acc@5: django 77.2% (n=114), pytest 70.6% (17), requests 83.3% (6),
flask 100.0% (3). `bm25v2`: django 64.0%, pytest 64.7%, requests 83.3%, flask 66.7%. The flask and
requests rows are 3 and 6 instances; one instance moves them by 33 or 17 points.

## What each step bought, and why

1. **Real BM25 is most of the gain (11.4% -> 57.9% Acc@5).** The baseline's notes guessed it:
   the issue names the code, but `ts_rank_cd` without idf weighed `sqlmigrate` like `field`, and
   without length normalisation the biggest symbols matched everything. With idf counted inside the
   snapshot and b = 0.75, the gold file is in the stored top 20 for 104 of 140 instances (baseline:
   55) *post-hoc*. Test files still fill 52.0% of django's top 10 *post-hoc* (baseline 63.8%).
2. **Lean class text: small but consistent (+1.4 Acc@5, +2.1 Acc@1).** Less than the baseline notes
   predicted, because BM25's length normalisation already defused most of the giant classes. It
   still removes a pure-noise signal and lowers the test share of django's top 10 to 45.9%.
3. **Identifiers mostly move the right file to the top (+13.6 Acc@1, +2.8 Acc@5).** Boosting what
   the issue spells as code, and rewarding a symbol whose name is exactly that identifier, matters
   most at rank 1 and at function level (+8.5 func Acc@5).
4. **The path field (+2.9 Acc@5, +4.3 Acc@10)** catches issues that name a module or command
   (`sqlmigrate`, `global_settings`) and traceback frames that name files.
5. **Excluding tests is worth +12.1 Acc@5 / +14.2 Acc@1 on top of everything else**, and +12.1 on top
   of plain BM25. It is a prior about the benchmark (SWE-bench gold patches never edit tests; checked
   against every Lite instance, none touches a path `filters.py` matches), which is why it is an
   explicit `-notests` variant and both numbers are published. With it the gold file is in the top
   20 for 127 of 140 instances *post-hoc*.

The weights (identifier boost 2, name weight 2, path weight 1, explicit-path weight 2, k1 = 1.2,
b = 0.75) were fixed before this run and not tuned on it. There is no dev split; any tuning against
these 140 instances would overfit the table. This run is the only full run of these variants.

## Latency

Retrieval only, same harness as the baseline. Measured on the i5-1235U laptop while a separate
CPU-bound training job kept the CPU at 100% load (not this project's), so treat these as upper bounds.

| | mean | p95 | max | django mean | django p95 |
|---|---|---|---|---|---|
| `bm25` (baseline) | 31.1 s | 113.7 s | 269.2 s | 31.4 s | 127.8 s |
| `bm25v2` | 2.53 s | 5.28 s | 9.37 s | 3.00 s | 5.54 s |
| `bm25v2-notests` | 0.53 s | 0.87 s | 4.70 s | 0.62 s | 0.92 s |

The target was p95 < 5 s on django. `bm25v2-notests` meets it by a wide margin (0.92 s). `bm25v2`
with test files does **not** (5.54 s): test files are 72% of a django snapshot's symbols and 72% of
its lexemes (29.4k of 41.0k symbols at one django commit, *post-hoc*), and the query reads every
symbol's tsvector once, so keeping them costs about 4-5x. What made the baseline slow, and what
fixed it, is in ADR 0004: one hashed pass over the snapshot instead of ranking every OR match,
fenced plans, and transaction-local `jit = off` (LLVM compilation alone took 6.3 s of one 7.5 s query).

## Where bm25v2-notests still misses (17 instances not in the top 10)

* **Vocabulary gaps.** Four misses share one gold file, `django/db/migrations/serializer.py`
  (django-11815, -12125, -14580, -17087); for all four the top 3 are other migration machinery
  (autodetector, writer, executor, recorder) or field definitions, i.e. the words of the issue fit
  the neighbourhood but not the serializer itself. django-10914 (`conf/global_settings.py`, a
  default value, already discussed in the baseline notes) and django-11564 (`conf/__init__.py`,
  ranked below three `contrib/staticfiles` modules) look like the same kind. This is what dense
  retrieval is for.
* **Right subsystem, wrong file.** django-11797 ranks `models/query.py` and `sql/query.py` over the
  gold `models/lookups.py`; django-15851 ranks `postgresql/creation.py` and `schema.py` over
  `postgresql/client.py`; pytest-7490 has `nodes.py` but not `skipping.py`. Graph expansion from the
  top hits (callers / callees) should reach these.
* **Non-library files.** `scripts/manage_translations.py` and pytest's `scripts/release-on-comment.py`
  reach the top 3 for two issues. `scripts/` is not a test directory, so the prior leaves it in;
  it is a candidate for a second, separately measured filter, not a silent change to this one.

## Indexing

Every snapshot was already in the database from the baseline run, so the indexing table in
`summary.md` shows 0 new snapshots and 0 parsed files (reuse ratio 0.0% means "nothing to do", not
"nothing reused"). The one-time cost of this retriever was the `lean_tsv` backfill: 127,772 class
rows in 202 s, a catalog-only column add, no re-index.
