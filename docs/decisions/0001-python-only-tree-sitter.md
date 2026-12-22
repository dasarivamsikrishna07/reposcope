# 0001: Python only for v1, parsed with tree-sitter

- Status: accepted
- Date: 2026-12-22

## Context

RepoScope is judged on one benchmark: SWE-bench Lite file and function localization. Every
instance in SWE-bench Lite is a Python repository (12 repos: django, sympy, scikit-learn,
sphinx, matplotlib, pytest, xarray, astropy, pylint, requests, seaborn, flask). Supporting a
second language before the first one has a number adds work that the eval cannot measure.

The indexer has to turn every `.py` file at a given commit into symbols (module, class,
function, method) with line spans, signatures and docstrings, plus import / call / inherit
edges. It runs on hundreds of commits, so it must be fast and must not need the project's
dependencies installed.

## Decision

1. v1 indexes Python files only. Other files are ignored.
2. Parsing uses tree-sitter (`tree-sitter` + `tree-sitter-python`), not the standard
   library `ast` module.

Why tree-sitter over `ast`:

- **Error tolerance.** `ast.parse` raises on the first syntax error and returns nothing.
  tree-sitter always returns a tree, marks the broken region as an `ERROR` node, and we keep
  every definition that parsed (`ParsedFile.error` records that the file was damaged; see
  `test_syntax_error_still_indexes`). Old commits contain Python 2 files, templates with
  `.py` extensions and deliberately broken test fixtures; dropping whole files would create
  holes in the graph.
- **One toolchain for later languages.** The same API and node-walking code style works for
  JavaScript, TypeScript, Go and Java grammars, so a second language is a new visitor, not a
  new parsing stack.
- **Byte offsets.** Nodes carry start/end bytes as well as rows, so we slice exact source
  text for signatures and chunks without re-tokenizing.

## Rejected alternatives

- **stdlib `ast`.** Simpler and no dependency, but fails whole-file on syntax errors and is
  Python-only by definition. Its node positions are also less convenient for slicing source.
- **jedi / a language server (pyright, pylsp).** Would give real type-aware resolution
  (`obj.method()` to the right class). Rejected for v1: it is orders of magnitude slower per
  file, and accurate answers need the project's dependencies installed in an environment that
  matches each base commit. With ~300 instances at different commits that means hundreds of
  environments. Static resolution (ADR 0003) is good enough to build the graph; the retrieval
  and agent layers handle the ambiguity.

## Consequences

- Edge resolution is purely syntactic and in-file; ambiguity is pushed to query time
  (ADR 0002, ADR 0003).
- Non-Python files that matter for some fixes (docs, `.cfg`, templates) are invisible to the
  index. Gold patches that touch only such files will count as misses, and `FAILURES.md`
  should say so.
- Adding a language later means a grammar package and a visitor that emits the same
  `Symbol` / `Edge` records; the storage and retrieval layers do not change.
