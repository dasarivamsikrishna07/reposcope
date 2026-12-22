# RepoScope eval `hybrid-flask-requests-pytest`

Acc@k = any gold item in top-k (Agentless/LocAgent convention), in %. MRR is computed over the top 20 kept items.

| retriever | scope | n | file Acc@1 | file Acc@3 | file Acc@5 | file Acc@10 | file MRR | func Acc@5 | func Acc@10 | func n | latency ms | p95 ms |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| bm25 | **overall** | 26 | 3.8 | 11.5 | 23.1 | 42.3 | 0.138 | 3.8 | 15.4 | 26 | 8374.6 | 28085.4 |
| bm25 | pallets/flask | 3 | 0.0 | 33.3 | 66.7 | 100.0 | 0.306 | 0.0 | 33.3 | 3 | 564.6 | 667.4 |
| bm25 | psf/requests | 6 | 0.0 | 16.7 | 50.0 | 83.3 | 0.196 | 16.7 | 33.3 | 6 | 363.5 | 632.0 |
| bm25 | pytest-dev/pytest | 17 | 5.9 | 5.9 | 5.9 | 17.6 | 0.089 | 0.0 | 5.9 | 17 | 12580.3 | 38278.0 |
| bm25v2-notests | **overall** | 26 | 42.3 | 69.2 | 76.9 | 88.5 | 0.575 | 50.0 | 61.5 | 26 | 178.7 | 329.6 |
| bm25v2-notests | pallets/flask | 3 | 33.3 | 66.7 | 100.0 | 100.0 | 0.511 | 33.3 | 66.7 | 3 | 116.3 | 124.4 |
| bm25v2-notests | psf/requests | 6 | 33.3 | 83.3 | 83.3 | 100.0 | 0.579 | 66.7 | 83.3 | 6 | 130.9 | 181.0 |
| bm25v2-notests | pytest-dev/pytest | 17 | 47.1 | 64.7 | 70.6 | 82.4 | 0.585 | 47.1 | 52.9 | 17 | 206.6 | 366.5 |
| dense-notests | **overall** | 26 | 42.3 | 69.2 | 80.8 | 88.5 | 0.597 | 46.2 | 61.5 | 26 | 1690.5 | 2384.8 |
| dense-notests | pallets/flask | 3 | 100.0 | 100.0 | 100.0 | 100.0 | 1.000 | 100.0 | 100.0 | 3 | 2123.5 | 3517.8 |
| dense-notests | psf/requests | 6 | 16.7 | 50.0 | 66.7 | 100.0 | 0.424 | 66.7 | 66.7 | 6 | 1384.0 | 1555.8 |
| dense-notests | pytest-dev/pytest | 17 | 41.2 | 70.6 | 82.4 | 82.4 | 0.588 | 29.4 | 52.9 | 17 | 1722.3 | 2384.8 |
| hybridv2-notests | **overall** | 26 | 46.2 | 73.1 | 84.6 | 88.5 | 0.615 | 61.5 | 69.2 | 26 | 1772.5 | 2315.0 |
| hybridv2-notests | pallets/flask | 3 | 66.7 | 100.0 | 100.0 | 100.0 | 0.778 | 66.7 | 100.0 | 3 | 1525.3 | 1658.7 |
| hybridv2-notests | psf/requests | 6 | 50.0 | 66.7 | 83.3 | 100.0 | 0.646 | 66.7 | 83.3 | 6 | 1495.7 | 2157.1 |
| hybridv2-notests | pytest-dev/pytest | 17 | 41.2 | 70.6 | 82.4 | 82.4 | 0.575 | 58.8 | 58.8 | 17 | 1913.8 | 2707.9 |

## Indexing (each instance's base commit, content-addressed)

| repo | instances | new snapshots | files in snapshots | parsed | reused | reuse % | index s |
|---|---|---|---|---|---|---|---|
| pallets/flask | 3 | 0 | 235 | 0 | 0 | 0.0 | 0.359 |
| psf/requests | 6 | 0 | 548 | 0 | 0 | 0.0 | 0.779 |
| pytest-dev/pytest | 17 | 0 | 3668 | 0 | 0 | 0.0 | 2.224 |
