# results/

One folder per eval run, written by `scripts/run_eval.py` (`reposcope.eval.runner.run`).

```
python scripts/run_eval.py --retrievers bm25 --repos flask,requests,pytest,django --run-id bm25-baseline
```

| file | contents |
|---|---|
| `<run_id>/instances.jsonl` | One JSON record per (instance, retriever), appended as each finishes. Fields: `instance_id`, `repo`, `retriever`, `ranked_files` (top 20), `ranked_functions` (top 20, `path::qualname`), `gold` (`files`, `functions` from the gold patch, functions resolved against our own index of the base commit), `latency_s` (retrieval only), `n_symbols`, `k`, `index` (snapshot id, commit, files, `parsed`, `reused`, `already_indexed`, indexing `seconds`). |
| `<run_id>/summary.json` | `retrievers.<name>` = `eval.metrics.aggregate()` (`overall` and `per_repo`: Acc@k / All@k / Recall@k / MRR at file and function level, latency mean / p50 / p95 / max (nearest-rank)); `indexing.<repo>` = totals over instances (new vs cached snapshots, files parsed vs reused, reuse ratio, index seconds). |
| `<run_id>/summary.md` | The same numbers as markdown tables. |
| `<run_id>/notes.md` | Hand-written failure analysis, when present. |
| `<run_id>/run.log` | Console log of the run (not committed: contains local paths). |

Conventions

* **Acc@k** = 1 if any gold item is in the top k (the Agentless / LocAgent "file-level accuracy").
  `All@k` requires every gold item. Instances whose gold set is empty at a level (e.g. a patch that
  only adds new functions) are excluded from that level's means; `n` says how many were scored.
* Only the top 20 items are stored, so **MRR is MRR@20**.
* Indexing and retrieval are timed separately. Indexing time includes the first, full parse of a
  repo; later base commits reuse every unchanged file version (content-addressed index).
* Instances are processed in a fixed order (repo, `created_at`, id). Re-running with the same
  `--run-id` resumes: (instance, retriever) pairs already in the JSONL are skipped and the summary is
  rebuilt from the whole file.
