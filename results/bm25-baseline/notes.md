# bm25-baseline: notes

Run: `python scripts/run_eval.py --retrievers bm25 --repos flask,requests,pytest,django --run-id bm25-baseline`
(140 SWE-bench Lite instances: django 114, pytest 17, requests 6, flask 3; k = 50 symbols per query).
All numbers below come from `summary.json` unless marked *post-hoc*.

## Headline

| scope | n | file Acc@1 | @3 | @5 | @10 | file MRR@20 | func Acc@5 | func Acc@10 |
|---|---|---|---|---|---|---|---|---|
| overall | 140 | 1.4% | 5.0% | 11.4% | 25.0% | 0.071 | 2.9% | 8.6% |
| django | 114 | 0.9% | 3.5% | 8.8% | 21.1% | 0.056 | 2.6% | 7.0% |
| pytest | 17 | 5.9% | 5.9% | 5.9% | 17.6% | 0.089 | 0.0% | 5.9% |
| requests | 6 | 0.0% | 16.7% | 50.0% | 83.3% | 0.195 | 16.7% | 33.3% |
| flask | 3 | 0.0% | 33.3% | 66.7% | 100.0% | 0.306 | 0.0% | 33.3% |

This is a weak baseline, and the reason is mostly fixable. The gold file was anywhere in the stored
top-20 for only 55 of 140 instances (39 of 114 for django).

## Why BM25 misses on django: five failures

| instance | gold | what the issue says | BM25 top 3 |
|---|---|---|---|
| django-11001 | `db/models/sql/compiler.py` (`SQLCompiler`) | names `SQLCompiler.get_order_by()` and `ordering_parts` outright | `tests/schema/tests.py`, `tests/migrations/test_autodetector.py`, `db/backends/base/operations.py` |
| django-11039 | `core/management/commands/sqlmigrate.py` | names `sqlmigrate`, `output_transaction`, `can_rollback_ddl` | `tests/schema/tests.py`, `tests/migrations/test_autodetector.py`, `tests/queries/tests.py` |
| django-11099 | `contrib/auth/validators.py` | names `ASCIIUsernameValidator` and `UnicodeUsernameValidator` | `tests/admin_views/tests.py`, `contrib/auth/management/commands/createsuperuser.py`, `core/management/commands/inspectdb.py` |
| django-11133 | `http/response.py` (`HttpResponseBase.make_bytes`) | "HttpResponse doesn't handle memoryview", plus sqlite/Postgres/BinaryField context | `tests/schema/tests.py`, `tests/field_deconstruction/tests.py`, `db/backends/sqlite3/base.py` |
| django-10914 | `conf/global_settings.py` (module-level constant) | "FILE_UPLOAD_PERMISSION", "File Uploads documentation", `FileSystemStorage`, `TemporaryUploadedFile` | `http/multipartparser.py`, `tests/forms_tests/tests/test_forms.py`, `tests/admin_views/tests.py` |

What goes wrong, in order of impact:

1. **Huge test classes rank first.** A class symbol's search text includes every member signature,
   so `SchemaTests`, `AutodetectorTests`, `OperationTests` and `FormsTestCase` hold thousands of
   distinct identifier tokens. The query is an OR of all issue terms, and `ts_rank_cd` with
   normalisation 32 (`rank/(rank+1)`) does not penalise document length. So these classes match
   almost every issue. `tests/schema/tests.py::SchemaTests` is the #1 function for most django
   misses. On average 63.8% of django's top-10 files are test files. SWE-bench gold patches never
   touch tests. *Post-hoc*, dropping test paths from the stored top 20 lifts django file Acc@5 from
   8.8% to 23.7% (Acc@10 from 21.1% to 32.5%) and overall Acc@5 from 11.4% to 27.1%. This is an
   underestimate, because the real ranking would pull non-test files up from below rank 20.
2. **Issue text is mostly not vocabulary mismatch here.** Four of the five issues above name the
   exact class, function or module to change. The terms are present. They are drowned by long prose
   (code samples, tracebacks, settings names) OR'ed into one query, where each rare and precise term
   (`SQLCompiler`, `sqlmigrate`) weighs about the same as a common one (`field`, `model`, `test`).
   There is no IDF weighting across the snapshot.
3. **Real vocabulary gaps exist too.** django-10914 asks for a *default value*, and the fix is a
   module-level constant in `global_settings.py`. The issue talks about uploads, storage and
   permissions in user-facing terms, and none of those words appear near the constant. django-11049
   (DurationField error message) is the same kind: the fix is in a message string, not an
   identifier. These cases are what dense or hybrid retrieval and graph expansion are for.
4. **Module-level gold.** Several gold "functions" are the module symbol itself (e.g.
   `django.conf.global_settings`), because the edit is outside any def or class. Module symbols are
   long and broad, so lexical scoring rarely puts them in the top 10.

Cheap next steps, in the retriever (not in the runner): exclude or down-weight `tests/` paths, add
length normalisation (`ts_rank_cd(..., 1|32)` or a true BM25 with doc-length), extract identifiers
from the issue (CamelCase, dotted names, backticked tokens) as a boosted sub-query, and index class
symbols without the concatenated member list.

## Indexing (content-addressed, from summary.json)

| repo | instances | new snapshots | parsed | reused | reuse % | index s |
|---|---|---|---|---|---|---|
| django | 114 | 113 | 12583 | 288624 | 95.8% | 2603.88 |
| pytest | 17 | 17 | 1478 | 2190 | 59.7% | 235.125 |
| requests | 6 | 6 | 333 | 215 | 39.2% | 32.386 |
| flask | 3 | 3 | 148 | 87 | 37.0% | 14.896 |

The first django snapshot parsed 2534 files in 54.0 s. Each later base commit re-parsed a median
of 35 changed files (out of about 2,700), and 95.8% of file versions were reused across the django
run. One django snapshot (django-14752) counts as cached rather than new. Its index work was
committed just before the first interruption, and the resumed run found the snapshot already in
the database, so its 0 parsed / 0 reused undercounts that instance slightly. The run had
to be resumed twice: once after the harness killed the process for low system memory, and once
after a Postgres deadlock with another process writing to `symbols` and `snapshot_files`.
`_index_with_retry` now retries that, and resume skipped the finished instances. Index seconds are
wall time on a shared machine, measured while another agent was writing embeddings into the same
database, so treat them as an upper bound.

## Latency

Mean retrieval latency is 31.1 s per query overall: django 31.4 s, pytest 41.9 s, requests 10.3 s,
flask 0.58 s. The max for a single django query was 269 s. `store.search` evaluates an OR of every
issue term against every symbol in the snapshot and ranks them all, and the database was under
concurrent write load. This latency is a property of the query shape, not a fair lexical baseline
number. Capping query terms and pre-filtering the snapshot would bring it down to milliseconds.
