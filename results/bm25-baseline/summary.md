# RepoScope eval `bm25-baseline`

Acc@k = any gold item in top-k (Agentless/LocAgent convention), in %. MRR is computed over the top 20 kept items.

| retriever | scope | n | file Acc@1 | file Acc@3 | file Acc@5 | file Acc@10 | file MRR | func Acc@5 | func Acc@10 | func n | latency ms | p95 ms |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| bm25 | **overall** | 140 | 1.4 | 5.0 | 11.4 | 25.0 | 0.071 | 2.9 | 8.6 | 140 | 31135.4 | 113702.9 |
| bm25 | django/django | 114 | 0.9 | 3.5 | 8.8 | 21.1 | 0.056 | 2.6 | 7.0 | 114 | 31427.5 | 127838.2 |
| bm25 | pallets/flask | 3 | 0.0 | 33.3 | 66.7 | 100.0 | 0.306 | 0.0 | 33.3 | 3 | 580.4 | 755.5 |
| bm25 | psf/requests | 6 | 0.0 | 16.7 | 50.0 | 83.3 | 0.195 | 16.7 | 33.3 | 6 | 10275.2 | 58614.4 |
| bm25 | pytest-dev/pytest | 17 | 5.9 | 5.9 | 5.9 | 17.6 | 0.089 | 0.0 | 5.9 | 17 | 41930.8 | 111276.3 |

## Indexing (each instance's base commit, content-addressed)

| repo | instances | new snapshots | files in snapshots | parsed | reused | reuse % | index s |
|---|---|---|---|---|---|---|---|
| django/django | 114 | 113 | 303905 | 12583 | 288624 | 95.8 | 2603.88 |
| pallets/flask | 3 | 3 | 235 | 148 | 87 | 37.0 | 14.896 |
| psf/requests | 6 | 6 | 548 | 333 | 215 | 39.2 | 32.386 |
| pytest-dev/pytest | 17 | 17 | 3668 | 1478 | 2190 | 59.7 | 235.125 |
