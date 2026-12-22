# 0002: Content-addressed index (file versions keyed by git blob sha)

- Status: accepted
- Date: 2026-12-22

## Context

SWE-bench Lite has ~300 instances across 12 repositories, each pinned to its own base
commit. django alone appears at dozens of commits. Most files are identical between two
nearby commits. Re-parsing and re-embedding the whole repo per commit would repeat almost all
of the work, and embeddings are the expensive part on a CPU.

## Decision

- The unit of storage is a **file version**: `(repo, path, blob_sha)`, where `blob_sha` is the
  git blob hash of the file contents. Symbols, chunks, edges and (later) embeddings hang off a
  file version.
- A **snapshot** `(repo, commit)` is only a mapping `path -> file_version`, read from
  `git ls-tree` at that commit.
- Indexing a new commit lists its blobs, looks them up, and parses only blobs not seen
  before. Everything else is a row insert into the snapshot mapping.
- `parse_file(path, source)` is a pure function with no I/O, so its output is fully
  determined by `(path, blob)` and is safe to cache this way.
- **Edges store the destination unresolved**: a best-guess qualified name (`dst_qualname`,
  may be `None`) plus the bare name (`dst_name`). They are resolved to symbols **at query
  time, inside one snapshot**, by joining against the symbols visible in that snapshot.
  Because no edge stores another file's symbol id, changing one file never requires
  rewriting edges that live in other files.

## Trade-offs

Query-time resolution is ambiguous in two common cases:

- **Bare names.** A call kept as `save` (receiver type unknown) can match many symbols in a
  snapshot.
- **Re-exports.** `from django.db.models import QuerySet` gives the guess
  `django.db.models.QuerySet`, but the class is defined in `django.db.models.query`. An exact
  qualname join misses it.

Planned mitigations: rank bare-name matches by import proximity (same module, then modules
the source file imports); follow `__init__.py` import edges one or two hops to map
re-exported names to their definition; report the resolution rate in the eval so we know how
much this costs.

## Rejected alternatives

- **Re-index each commit from scratch.** Simple, but slow, and duplicates embeddings for
  every unchanged file at every commit.
- **Store resolved symbol ids on edges.** Faster queries, but edits cascade: changing or
  renaming a definition in one file invalidates edges in every file that refers to it, so
  incremental indexing turns back into near-full re-indexing.

## Consequences

- Incremental indexing cost scales with the number of changed blobs, which is what the week 1
  milestone measures (re-index after a diff under 10% of full time).
- Graph queries (`callers`, graph exploration) must always run with a snapshot in scope, and
  do a join on names instead of an id lookup. Indexes on `dst_name` and `dst_qualname` are
  required.
- The embedding cache can be keyed by chunk content hash, which falls out of this design.
