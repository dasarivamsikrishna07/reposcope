# 0004: Lexical retrieval v2 (real BM25 in one pass, lean class text, issue identifiers)

- Status: accepted
- Date: 2026-12-22

## Context

The first lexical baseline (`bm25`, `store.search`) reached file Acc@5 11.4% on 140 SWE-bench Lite
instances, with a mean query latency of 31 s (p95 114 s). The failure analysis in
`results/bm25-baseline/notes.md` named the causes: class symbols whose search text concatenates every
member signature (so giant test classes match every issue), no length normalisation and no idf in
`ts_rank_cd(.., 32)`, precise identifiers drowned in a flat OR of all issue words, test files filling
the top 10, and a query shape that ranks every symbol matching any word.

## Decision

- Keep `bm25` byte-for-byte as it was, so its results row stays reproducible. Add `bm25v2` as a
  separate retriever (`retrieval/bm25v2.py`) whose every change is a switch in `BM25Config`, and
  register the ablation ladder (`bm25v2-plain`, `-lean`, `-ident`, `bm25v2`, `-notests`) so each
  step is a measured row.
- **Scoring is Okapi BM25** (k1 = 1.2, b = 0.75, Lucene idf) over the stored `tsv`, with document
  frequencies counted inside the snapshot. One SQL statement unnests each snapshot symbol's tsvector,
  keeps the lexemes in the query (hashed `= ANY`), and gets tf, df and document length from that one
  pass; BM25 is a GROUP BY over the matching pairs. Document length is the tsvector's distinct-lexeme
  count, the only length Postgres stores.
- **No re-index.** Class symbols get a new nullable column `lean_tsv` (path, qualname, header,
  docstring), which is a catalog-only `ALTER TABLE`. Existing class rows are backfilled once
  (`store.backfill_lean_tsv`, 127,772 rows in 202 s here) and lazily per snapshot; new file versions
  get it from the indexer. `tsv` is untouched.
- **Issue identifiers** (`retrieval/query.py`): backticked code, snake_case, CamelCase, calls, dotted
  names, `.py` paths and traceback frames. Their terms get query weight 2; a symbol whose name equals
  one gets `2 * idf(name)`; files matching a mentioned path get `2 * ln(1 + files / matches)`; and
  query terms are also scored against path tokens as a second BM25 field.
- **Test files** are an explicit prior (`retrieval/filters.py`, `exclude_tests`), never a hidden
  default: results are reported with and without it. The pattern is shared verbatim by Python and
  the SQL filter, and no SWE-bench Lite gold patch touches a path it matches.
- All weights are round numbers fixed before the eval. There is no dev split yet, and tuning them on
  the 140 eval instances would overfit the table.

## Trade-offs

- A query still reads every symbol's tsvector in the snapshot (~40k on django); it does not use the
  GIN index. That index covers every file version of every snapshot (630k symbols), and an issue's
  common terms have posting lists that cover most of it, so GIN candidate generation was not
  pursued (not measured). The pass costs ~1-2 s on django on this laptop under load (see the run's
  latency); a per-snapshot term table would make it milliseconds, at the price of a much larger index.
- Plan stability needed `OFFSET 0` fences and transaction-local `jit = off` / `work_mem = 64MB`:
  the planner cannot estimate how few lexemes match, and its unfenced choices (whole-index scans,
  1M-row sorts, 6 s of LLVM compilation) were each slower than the query itself.
- `lean_tsv` is filled by an UPDATE right after the COPY of a new file version (one statement per
  file with classes). Cheap, but it leaves one dead tuple per class row until vacuum.
