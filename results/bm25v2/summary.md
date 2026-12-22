# RepoScope eval `bm25v2`

Acc@k = any gold item in top-k (Agentless/LocAgent convention), in %. MRR is computed over the top 20 kept items.

| retriever | scope | n | file Acc@1 | file Acc@3 | file Acc@5 | file Acc@10 | file MRR | func Acc@5 | func Acc@10 | func n | latency ms | p95 ms |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| bm25v2 | **overall** | 140 | 37.9 | 57.1 | 65.0 | 73.6 | 0.503 | 41.4 | 47.9 | 140 | 2528.5 | 5275.8 |
| bm25v2 | django/django | 114 | 40.4 | 57.0 | 64.0 | 71.9 | 0.512 | 41.2 | 46.5 | 114 | 3004.0 | 5535.9 |
| bm25v2 | pallets/flask | 3 | 33.3 | 33.3 | 66.7 | 100.0 | 0.456 | 33.3 | 33.3 | 3 | 149.8 | 206.8 |
| bm25v2 | psf/requests | 6 | 33.3 | 66.7 | 83.3 | 100.0 | 0.565 | 66.7 | 66.7 | 6 | 125.7 | 169.3 |
| bm25v2 | pytest-dev/pytest | 17 | 23.5 | 58.8 | 64.7 | 70.6 | 0.425 | 35.3 | 52.9 | 17 | 608.2 | 1198.3 |
| bm25v2-ident | **overall** | 140 | 33.6 | 55.0 | 62.1 | 69.3 | 0.467 | 37.1 | 43.6 | 140 | 2852.3 | 6464.9 |
| bm25v2-ident | django/django | 114 | 36.0 | 57.0 | 63.2 | 68.4 | 0.481 | 36.8 | 42.1 | 114 | 3405.2 | 6697.1 |
| bm25v2-ident | pallets/flask | 3 | 33.3 | 33.3 | 33.3 | 100.0 | 0.437 | 33.3 | 33.3 | 3 | 173.8 | 238.0 |
| bm25v2-ident | psf/requests | 6 | 33.3 | 50.0 | 66.7 | 83.3 | 0.500 | 50.0 | 50.0 | 6 | 118.0 | 186.5 |
| bm25v2-ident | pytest-dev/pytest | 17 | 17.6 | 47.1 | 58.8 | 64.7 | 0.371 | 35.3 | 52.9 | 17 | 582.8 | 1311.1 |
| bm25v2-lean | **overall** | 140 | 20.0 | 46.4 | 59.3 | 68.6 | 0.360 | 28.6 | 37.1 | 140 | 2788.5 | 6116.4 |
| bm25v2-lean | django/django | 114 | 21.1 | 43.9 | 57.9 | 67.5 | 0.361 | 28.9 | 36.8 | 114 | 3328.2 | 7350.2 |
| bm25v2-lean | pallets/flask | 3 | 0.0 | 66.7 | 66.7 | 100.0 | 0.325 | 33.3 | 33.3 | 3 | 148.7 | 205.0 |
| bm25v2-lean | psf/requests | 6 | 16.7 | 50.0 | 83.3 | 83.3 | 0.427 | 33.3 | 50.0 | 6 | 127.0 | 163.4 |
| bm25v2-lean | pytest-dev/pytest | 17 | 17.6 | 58.8 | 58.8 | 64.7 | 0.337 | 23.5 | 35.3 | 17 | 573.9 | 1103.2 |
| bm25v2-notests | **overall** | 140 | 52.1 | 67.1 | 77.1 | 87.9 | 0.626 | 50.0 | 57.9 | 140 | 528.3 | 868.6 |
| bm25v2-notests | django/django | 114 | 54.4 | 66.7 | 77.2 | 87.7 | 0.638 | 50.0 | 57.0 | 114 | 617.9 | 917.8 |
| bm25v2-notests | pallets/flask | 3 | 33.3 | 66.7 | 100.0 | 100.0 | 0.511 | 33.3 | 66.7 | 3 | 89.9 | 112.7 |
| bm25v2-notests | psf/requests | 6 | 33.3 | 83.3 | 83.3 | 100.0 | 0.579 | 66.7 | 83.3 | 6 | 94.5 | 113.7 |
| bm25v2-notests | pytest-dev/pytest | 17 | 47.1 | 64.7 | 70.6 | 82.4 | 0.585 | 47.1 | 52.9 | 17 | 157.5 | 231.2 |
| bm25v2-plain | **overall** | 140 | 17.9 | 44.3 | 57.9 | 68.6 | 0.336 | 25.0 | 34.3 | 140 | 2867.1 | 5862.5 |
| bm25v2-plain | django/django | 114 | 18.4 | 43.0 | 57.0 | 67.5 | 0.335 | 23.7 | 34.2 | 114 | 3411.6 | 5984.0 |
| bm25v2-plain | pallets/flask | 3 | 0.0 | 33.3 | 66.7 | 100.0 | 0.242 | 33.3 | 33.3 | 3 | 172.5 | 190.0 |
| bm25v2-plain | psf/requests | 6 | 16.7 | 50.0 | 66.7 | 83.3 | 0.412 | 33.3 | 33.3 | 6 | 134.1 | 212.5 |
| bm25v2-plain | pytest-dev/pytest | 17 | 17.6 | 52.9 | 58.8 | 64.7 | 0.331 | 29.4 | 35.3 | 17 | 655.4 | 1302.9 |
| bm25v2-plain-notests | **overall** | 140 | 35.0 | 62.1 | 70.0 | 76.4 | 0.499 | 35.0 | 47.1 | 140 | 423.8 | 746.7 |
| bm25v2-plain-notests | django/django | 114 | 37.7 | 62.3 | 69.3 | 77.2 | 0.510 | 33.3 | 46.5 | 114 | 495.9 | 1091.5 |
| bm25v2-plain-notests | pallets/flask | 3 | 0.0 | 33.3 | 100.0 | 100.0 | 0.278 | 33.3 | 33.3 | 3 | 58.5 | 67.0 |
| bm25v2-plain-notests | psf/requests | 6 | 16.7 | 66.7 | 83.3 | 83.3 | 0.431 | 33.3 | 50.0 | 6 | 81.1 | 106.3 |
| bm25v2-plain-notests | pytest-dev/pytest | 17 | 29.4 | 64.7 | 64.7 | 64.7 | 0.486 | 47.1 | 52.9 | 17 | 125.9 | 172.0 |

## Indexing (each instance's base commit, content-addressed)

| repo | instances | new snapshots | files in snapshots | parsed | reused | reuse % | index s |
|---|---|---|---|---|---|---|---|
| django/django | 114 | 0 | 303905 | 0 | 0 | 0.0 | 15.671 |
| pallets/flask | 3 | 0 | 235 | 0 | 0 | 0.0 | 0.414 |
| psf/requests | 6 | 0 | 548 | 0 | 0 | 0.0 | 0.802 |
| pytest-dev/pytest | 17 | 0 | 3668 | 0 | 0 | 0.0 | 2.077 |
