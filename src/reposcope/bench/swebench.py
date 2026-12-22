"""SWE-bench Lite loader and gold-location extraction.

The dataset is fetched from the Hugging Face datasets-server JSON ``/rows`` API with
plain ``urllib`` (no ``datasets``/``pyarrow`` dependency) and cached as JSONL under
``<repo>/data/`` (override with ``REPOSCOPE_DATA_DIR``).
"""

from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

DATASET = "princeton-nlp/SWE-bench_Lite"
SPLIT = "test"
EXPECTED_ROWS = 300
ROWS_API = "https://datasets-server.huggingface.co/rows"
PAGE_SIZE = 100  # datasets-server maximum

Symbol = tuple[str, int, int]
"""``(qualname, start_line, end_line)`` with 1-based inclusive lines in the original file."""
SymbolsFor = Callable[[str], Sequence[Symbol]]


@dataclass(frozen=True)
class Instance:
    """One SWE-bench task."""

    instance_id: str
    repo: str
    base_commit: str
    problem_statement: str
    patch: str
    test_patch: str
    created_at: str
    version: str


@dataclass(frozen=True)
class FileChange:
    """One file touched by a diff. ``path`` is the path at the base commit (new path for added files)."""

    path: str
    new_path: str
    status: str  # "modified" | "added" | "deleted" | "renamed"
    changed_lines: frozenset[int] = frozenset()  # 1-based line numbers in the ORIGINAL file
    hunk_functions: frozenset[str] = frozenset()  # approximate qualnames from hunk text


@dataclass(frozen=True)
class GoldLocations:
    """Files and functions a gold patch edits.

    ``functions`` entries are ``"path::qualname"``. Module-level edits outside any symbol
    contribute a file but no function.
    """

    files: frozenset[str]
    functions: frozenset[str]
    changes: tuple[FileChange, ...] = field(default=())


# --------------------------------------------------------------------------- diff parsing

_HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@ ?(.*)$")
_DEF_RE = re.compile(r"^(\s*)(?:async\s+def|def|class)\s+([A-Za-z_]\w*)")


def _strip_prefix(p: str) -> str:
    p = p.strip().split("\t", 1)[0]
    if p.startswith(("a/", "b/")):
        return p[2:]
    return p


@dataclass
class _FileAcc:
    old: str
    new: str
    status: str = "modified"
    lines: set[int] = field(default_factory=set)
    funcs: set[str] = field(default_factory=set)


class _ScopeStack:
    """Indentation-based def/class stack used by the approximate fallback."""

    def __init__(self) -> None:
        self._stack: list[tuple[int, str]] = []

    def feed(self, text: str) -> None:
        m = _DEF_RE.match(text)
        if m is None:
            return
        indent = len(m.group(1).expandtabs(4))
        while self._stack and self._stack[-1][0] >= indent:
            self._stack.pop()
        self._stack.append((indent, m.group(2)))

    def dedent(self, text: str) -> None:
        """Pop scopes closed by a non-blank, non-def line at lower-or-equal indentation."""
        if not text.strip() or _DEF_RE.match(text):
            return
        indent = len(text) - len(text.lstrip())
        while self._stack and self._stack[-1][0] >= indent:
            self._stack.pop()

    def qualname(self) -> str | None:
        return ".".join(name for _, name in self._stack) or None


def _parse_hunks(acc: _FileAcc, body: list[str]) -> None:
    i = 0
    while i < len(body):
        m = _HUNK_RE.match(body[i])
        if m is None:
            i += 1
            continue
        old_line = int(m.group(1))
        scope = _ScopeStack()
        scope.feed(m.group(5))
        i += 1
        while i < len(body) and not body[i].startswith("@@"):
            line = body[i]
            tag, text = (line[:1], line[1:]) if line else (" ", "")
            if tag == "\\":  # "\ No newline at end of file"
                i += 1
                continue
            if tag == " ":
                scope.dedent(text)
                scope.feed(text)
                old_line += 1
            elif tag == "-":
                scope.dedent(text)
                scope.feed(text)
                acc.lines.add(old_line)
                q = scope.qualname()
                if q:
                    acc.funcs.add(q)
                old_line += 1
            elif tag == "+":
                # Insertion sits between old_line-1 and old_line; attribute it to the previous line.
                acc.lines.add(max(old_line - 1, 1))
                q = scope.qualname()
                if q:
                    acc.funcs.add(q)
            else:
                break
            i += 1


def parse_diff(patch: str) -> list[FileChange]:
    """Parse a git unified diff into per-file changes (original-file line numbers)."""
    accs: list[_FileAcc] = []
    bodies: list[list[str]] = []
    cur: _FileAcc | None = None
    for line in patch.splitlines():
        if line.startswith("diff --git "):
            parts = line[len("diff --git ") :].split(" b/", 1)
            old = _strip_prefix(parts[0])
            new = parts[1] if len(parts) == 2 else old
            cur = _FileAcc(old=old, new=new)
            accs.append(cur)
            bodies.append([])
            continue
        if cur is None:
            continue
        body = bodies[-1]
        if body:  # once inside hunks, everything up to the next "diff --git" is hunk text
            body.append(line)
            continue
        if line.startswith("new file mode"):
            cur.status = "added"
        elif line.startswith("deleted file mode"):
            cur.status = "deleted"
        elif line.startswith("rename from "):
            cur.old, cur.status = line[len("rename from ") :], "renamed"
        elif line.startswith("rename to "):
            cur.new, cur.status = line[len("rename to ") :], "renamed"
        elif line.startswith("--- "):
            if line[4:].strip() != "/dev/null":
                cur.old = _strip_prefix(line[4:])
        elif line.startswith("+++ "):
            if line[4:].strip() != "/dev/null":
                cur.new = _strip_prefix(line[4:])
        elif line.startswith("@@"):
            body.append(line)
    out: list[FileChange] = []
    for acc, body in zip(accs, bodies, strict=True):
        _parse_hunks(acc, body)
        path = acc.new if acc.status == "added" else acc.old
        lines = frozenset() if acc.status == "added" else frozenset(acc.lines)
        out.append(FileChange(path, acc.new, acc.status, lines, frozenset(acc.funcs)))
    return out


def _innermost(symbols: Iterable[Symbol], line: int) -> str | None:
    best: Symbol | None = None
    for sym in symbols:
        _, start, end = sym
        if start <= line <= end and (best is None or (end - start) < (best[2] - best[1])):
            best = sym
    return best[0] if best else None


def gold_locations(patch: str, symbols_for: SymbolsFor | None = None) -> GoldLocations:
    """Extract gold files and functions from a gold ``patch`` (never pass ``test_patch``).

    Files: every path the patch touches (any extension); added files use their new path,
    deleted/renamed files their original path.

    Functions: if ``symbols_for(path)`` is given (symbols of the file at ``base_commit``),
    each changed original line maps to the innermost enclosing symbol. Otherwise an
    APPROXIMATE fallback reads the hunk header context (``@@ -a,b +c,d @@ def foo(self):``)
    plus def/class lines seen inside the hunk, tracking nesting by indentation. It can miss
    the outer class when the header shows only a method, and attributes pure insertions to
    the preceding scope.
    """
    changes = parse_diff(patch)
    files: set[str] = set()
    functions: set[str] = set()
    for ch in changes:
        files.add(ch.path)
        if ch.status == "added":
            continue
        if symbols_for is not None:
            syms = list(symbols_for(ch.path))
            for ln in ch.changed_lines:
                q = _innermost(syms, ln)
                if q:
                    functions.add(f"{ch.path}::{q}")
        else:
            functions.update(f"{ch.path}::{q}" for q in ch.hunk_functions)
    return GoldLocations(frozenset(files), frozenset(functions), tuple(changes))


# --------------------------------------------------------------------------- dataset loading


def data_dir() -> Path:
    """Cache directory: ``$REPOSCOPE_DATA_DIR`` or ``<project root>/data``."""
    env = os.environ.get("REPOSCOPE_DATA_DIR")
    return Path(env) if env else Path(__file__).resolve().parents[3] / "data"


def _cache_path(cache_dir: Path | None) -> Path:
    return (cache_dir or data_dir()) / "swebench_lite_test.jsonl"


def _fetch_json(url: str, retries: int = 4) -> dict[str, Any]:
    req = urllib.request.Request(url, headers={"User-Agent": "reposcope-bench/0.1"})
    for attempt in range(retries):
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                data: dict[str, Any] = json.load(resp)
                return data
        except (urllib.error.URLError, TimeoutError) as exc:
            if attempt == retries - 1:
                raise RuntimeError(f"failed to fetch {url}: {exc}") from exc
            time.sleep(2**attempt)
    raise AssertionError("unreachable")


def download(cache_dir: Path | None = None) -> Path:
    """Download all rows via the datasets-server API and write the JSONL cache."""
    path = _cache_path(cache_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    gi = path.parent / ".gitignore"
    if not gi.exists():
        gi.write_text("*\n", encoding="utf-8")
    rows: list[dict[str, Any]] = []
    offset, total = 0, None
    while total is None or offset < total:
        q = urllib.parse.urlencode(
            {"dataset": DATASET, "config": "default", "split": SPLIT, "offset": offset, "length": PAGE_SIZE}
        )
        page = _fetch_json(f"{ROWS_API}?{q}")
        total = int(page.get("num_rows_total", EXPECTED_ROWS))
        batch = [r["row"] for r in page["rows"]]
        if not batch:
            break
        rows.extend(batch)
        offset += len(batch)
    if len(rows) != total:
        raise RuntimeError(f"expected {total} rows, got {len(rows)}")
    tmp = path.with_suffix(".tmp")
    with tmp.open("w", encoding="utf-8") as fh:
        for r in rows:
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")
    tmp.replace(path)
    return path


def _to_instance(r: dict[str, Any]) -> Instance:
    return Instance(
        instance_id=str(r["instance_id"]),
        repo=str(r["repo"]),
        base_commit=str(r["base_commit"]),
        problem_statement=str(r["problem_statement"]),
        patch=str(r["patch"]),
        test_patch=str(r.get("test_patch", "")),
        created_at=str(r.get("created_at", "")),
        version=str(r.get("version", "")),
    )


def load_instances(
    repos: list[str] | None = None,
    *,
    cache_dir: Path | None = None,
    refresh: bool = False,
) -> list[Instance]:
    """Load SWE-bench Lite (downloading once). ``repos`` filters by ``owner/name``."""
    path = _cache_path(cache_dir)
    if refresh or not path.exists():
        download(cache_dir)
    with path.open(encoding="utf-8") as fh:
        items = [_to_instance(json.loads(line)) for line in fh if line.strip()]
    if repos:
        wanted = set(repos)
        items = [i for i in items if i.repo in wanted]
    return items


def summary(instances: list[Instance] | None = None) -> str:
    """Human-readable counts per repo plus gold-patch file-count distribution."""
    insts = instances if instances is not None else load_instances()
    per_repo = Counter(i.repo for i in insts)
    nfiles = Counter(len(gold_locations(i.patch).files) for i in insts)
    lines = [f"SWE-bench Lite ({SPLIT}): {len(insts)} instances, {len(per_repo)} repos"]
    lines += [f"  {repo:<32} {n:>4}" for repo, n in per_repo.most_common()]
    lines.append("gold files per patch: " + ", ".join(f"{k}={v}" for k, v in sorted(nfiles.items())))
    return "\n".join(lines)


if __name__ == "__main__":
    print(summary())
