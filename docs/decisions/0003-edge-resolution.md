# 0003: Static, in-file edge resolution

- Status: accepted
- Date: 2026-12-22

## Context

The graph needs `imports`, `calls` and `inherits` edges. ADR 0001 rules out type inference,
and ADR 0002 says edges are stored unresolved and joined at query time. This ADR records how
much `src/reposcope/parser.py` resolves inside one file, so the limits are explicit.

Every edge is `Edge(src, kind, dst_name, dst_qualname)`. `src` is the qualname of the
enclosing symbol, `dst_name` is always the last dotted segment, and `dst_qualname` is the
best static guess or `None`.

## Rules as implemented

**Module names.** `module_name()` maps a path to a dotted name: strips a leading `src/` and
`.py`, and `pkg/__init__.py` names the package `pkg`.

**Imports** (recorded as `imports` edges from the scope where they appear, and added to a
single file-wide alias map `local name -> qualname`):

- `import a.b.c` -> edge to `a.b.c`; binds `a -> a` (only if `a` is not already bound).
- `import a.b as x` -> edge to `a.b`; binds `x -> a.b`.
- `from m import n` / `from m import n as x` -> edge to `m.n`; binds `n` (or `x`) to `m.n`.
- Relative imports: the number of leading dots gives the level. Level 1 is the current
  package (the module's parent, or the module itself for `__init__.py`); each extra dot drops
  one more component. `from .pricing import total` in `shop/orders.py` -> `shop.pricing.total`.
- `from m import *` -> one edge to `m`; no names are bound.
- Later imports overwrite earlier ones for the same local name ("last import wins").

**Module-level forward references.** Before visiting bodies, a first pass collects every
top-level `def` and `class` (including decorated ones), so a function can resolve a class
defined further down the file.

**Name resolution** for a call target or base class, given its dotted parts `head.rest...`:

1. `self.m` / `cls.m` (exactly one attribute) inside a class -> `<Class>.m`.
2. `head` in the alias map -> `alias[head].rest...`.
3. `head` a module-level definition -> `<module>.head.rest...`.
4. Otherwise `dst_qualname = None`, `dst_name` = last segment.

If the callee is not a plain name/attribute chain (e.g. `get_manager().filter(...)`), only the
final attribute name is kept (`filter`, unresolved). Callees that are not attributes at all
(e.g. `handlers[k]()`) produce no edge.

**Scopes.**

- Each `def` / `class` is a symbol; calls are attributed to the innermost enclosing
  definition. Call collection does not descend into nested definitions, so a nested
  function's calls belong to it, not to its parent (see `test_calls_resolution`).
- Functions directly in a class body are `method`; anything deeper is `function`. Inside a
  nested function, `self`/`cls` still refer to the enclosing class.
- Statements in a class body (outside methods) are attributed to the class.
- `if`, `try/except/else/finally` and `with` blocks are walked as blocks in the same scope,
  so `try: import ujson / except ImportError: import json` and `if TYPE_CHECKING:` imports are
  recorded, and definitions inside them are indexed. Their conditions are scanned for calls.
- Decorator calls (`@app.route(...)`) are attributed to the enclosing scope, not the
  decorated function. A decorated definition's line span starts at its first decorator.

**Inheritance.** Base classes that are names or attribute chains become `inherits` edges,
resolved by the same rules. Keyword arguments (`metaclass=...`) and subscripted bases
(`Generic[T]`) are skipped.

## Known limitations

- **Dynamic dispatch / attribute types.** `obj.save()` where `obj` is a parameter or local
  stays as bare `save`. `self.repo.save()` (two attributes) is also unresolved. Local variables
  and parameters that shadow an import are not detected, so they can produce a wrong guess.
- **Decorators that wrap.** A decorator that returns a different callable is invisible; the
  edge points at the original definition. Bare decorators (`@staticmethod`, `@property`) are
  not recorded as edges, only decorator calls.
- **Star imports.** Names that come in through `from m import *` resolve to nothing; they
  remain bare names for query-time matching.
- **Re-exports.** Import targets are taken literally (`django.db.models.QuerySet`), not
  followed to the defining module (see ADR 0002 mitigations).
- **Order and scope of imports.** The alias map is file-wide and filled in source order: an
  import inside one function also affects later code elsewhere in the file, and code above a
  module-level import does not see it.
- **Blocks not walked.** Definitions and imports inside `for`, `while` and `match` blocks are
  not indexed as symbols; only their calls are collected.
- **Syntax errors.** Code inside tree-sitter `ERROR` nodes may be lost; the file is flagged
  with `error=True`.

## Consequences

The parser is fast, dependency-free and fully unit-tested on a fixture
(`tests/fixtures/shop/orders.py`). The measurable cost of these limitations is the share of
edges with `dst_qualname = None` and the query-time resolution rate; both should be reported
alongside the retrieval results before deciding whether a heavier resolver is worth it.
