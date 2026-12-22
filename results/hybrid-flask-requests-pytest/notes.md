# hybrid-flask-requests-pytest: notes

Run: `python scripts/run_eval.py --retrievers bm25v2-notests,dense-notests,hybridv2-notests,bm25 --repos flask,requests,pytest --run-id hybrid-flask-requests-pytest`
after `python scripts/embed_snapshots.py --repos flask,requests,pytest --exclude-tests`.

**This is a subset: 26 instances (pytest 17, requests 6, flask 3), not the 140 of the other runs.**
Do not compare its numbers with the 140-instance rows; compare rows of this run with each other.
All numbers are from this run's `summary.json` unless marked *post-hoc*.

## Why a subset

Dense retrieval needs every candidate symbol embedded, at ~6 symbols/s on this CPU (measured here:
27,833 symbols in 4,749 s while another CPU-bound job shared the machine). The 26 base commits of
these three repos hold 27.8k distinct non-test symbols (68k with tests); the 114 django base commits
hold 510k distinct symbols, which would be about a day of encoding. So dense and hybrid are run on
the three small repos only, and only in their `-notests` form, which needs only non-test symbols
embedded. `bm25` (the unchanged baseline) is re-run here so the subset has its own baseline row; it
reproduces the baseline run's per-repo accuracy exactly (flask 66.7%, requests 50.0%, pytest 5.9%
file Acc@5).

## Results (n = 26)

| retriever | file Acc@1 | @3 | @5 | @10 | MRR@20 | func Acc@5 | func Acc@10 | mean latency | p95 |
|---|---|---|---|---|---|---|---|---|---|
| `bm25` (baseline) | 3.8% | 11.5% | 23.1% | 42.3% | 0.138 | 3.8% | 15.4% | 8.37 s | 28.09 s |
| `bm25v2-notests` | 42.3% | 69.2% | 76.9% | 88.5% | 0.575 | 50.0% | 61.5% | 0.18 s | 0.33 s |
| `dense-notests` | 42.3% | 69.2% | 80.8% | 88.5% | 0.597 | 46.2% | 61.5% | 1.69 s | 2.38 s |
| `hybridv2-notests` | 46.2% | 73.1% | 84.6% | 88.5% | 0.615 | 61.5% | 69.2% | 1.77 s | 2.32 s |

`hybridv2-notests` = RRF (k = 60, depth 100) of `bm25v2-notests` and `dense-notests`.

## Reading it

* **Fusion helps, and only adds.** Against `bm25v2-notests`, hybrid gains two instances at Acc@5
  (pytest-7168, pytest-7490) and loses none *post-hoc*. The two single retrievers disagree on 3
  instances (dense alone finds pytest-5413 and -7490, BM25 alone finds requests-2148), which is the
  situation rank fusion is for. The biggest gain is at function level (+11.5 Acc@5).
* **Dense is competitive with the improved BM25 on these repos** (80.8% vs 76.9% Acc@5, i.e. one
  instance), and perfect on flask's 3. With n = 26 a one-instance difference is 3.8 points: these
  are directions, not significant differences.
* **Latency is most likely the encoder.** The dense query encodes up to 512 tokens of issue text
  with bge-small on CPU; the exact cosine scan over a few thousand vectors per snapshot should be
  tens of milliseconds (the dense module's own measurement), though the two were not timed
  separately in this run. Hybrid's latency is dense plus BM25. Both stay under 2.4 s p95 here.
* The django result for dense and hybrid is still unknown; django is 114 of the 140 instances and
  where lexical retrieval had the most trouble. Embedding its non-test symbols (fewer than the 510k
  total, as test files are ~72% of a django snapshot's symbols) is the next cost to pay.
