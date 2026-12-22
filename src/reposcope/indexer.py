"""Index a git repository at a commit, reading straight from git objects.

No checkout is needed: `git ls-tree` lists (path, blob sha) for the commit and `git cat-file --batch`
streams only the blobs we have never parsed. Indexing a second commit of the same repo therefore
costs one ls-tree plus the files that actually changed (docs/decisions/0002-content-addressed-index.md).
"""
from __future__ import annotations

import subprocess
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import psycopg

from . import store
from .parser import parse_file

SKIP_DIRS = (".git/", "node_modules/", ".tox/", ".venv/", "venv/", "build/", "dist/")
MAX_FILE_BYTES = 1_000_000  # generated / vendored giants; parse cost with no localization value


@dataclass(frozen=True)
class IndexReport:
    repo: str
    commit: str
    snapshot_id: int
    files: int
    parsed: int          # new file versions parsed this run
    reused: int          # file versions shared with earlier snapshots
    skipped: int
    parse_errors: int
    symbols: int
    seconds: float
    already_indexed: bool = False


def _git(repo: Path, *args: str) -> bytes:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True).stdout


def resolve_commit(repo: Path, rev: str) -> str:
    return _git(repo, "rev-parse", "--verify", f"{rev}^{{commit}}").decode().strip()


def list_python_files(repo: Path, commit: str) -> dict[str, tuple[str, int]]:
    """path -> (blob sha, size) for every .py blob in the commit."""
    out = _git(repo, "ls-tree", "-r", "-z", "--long", commit)
    files: dict[str, tuple[str, int]] = {}
    for entry in out.split(b"\0"):
        if not entry:
            continue
        meta, path_b = entry.split(b"\t", 1)
        _mode, kind, sha, size = meta.decode().split()
        path = path_b.decode("utf-8", errors="replace")
        if kind != "blob" or not path.endswith(".py") or any(d in f"/{path}" for d in
                                                             ("/" + s for s in SKIP_DIRS)):
            continue
        files[path] = (sha, int(size) if size.isdigit() else 0)
    return files


def read_blobs(repo: Path, shas: list[str]) -> Iterator[tuple[str, bytes]]:
    """Stream blob contents with one `git cat-file --batch` process."""
    if not shas:
        return
    proc = subprocess.Popen(["git", "-C", str(repo), "cat-file", "--batch"],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    assert proc.stdin is not None and proc.stdout is not None
    try:
        for sha in shas:
            proc.stdin.write(sha.encode() + b"\n")
            proc.stdin.flush()
            header = proc.stdout.readline().split()
            if len(header) < 3 or header[1] != b"blob":
                continue
            size = int(header[2])
            data = proc.stdout.read(size)
            proc.stdout.read(1)  # trailing newline
            yield sha, data
    finally:
        proc.stdin.close()
        proc.wait()


def index_commit(conn: psycopg.Connection, repo_path: Path, rev: str = "HEAD",
                 name: str | None = None) -> IndexReport:
    t0 = time.perf_counter()
    repo_path = repo_path.resolve()
    repo_name = name or repo_path.name
    commit = resolve_commit(repo_path, rev)
    store.init_schema(conn)
    rid = store.repo_id(conn, repo_name)

    existing = store.snapshot_id(conn, rid, commit)
    if existing is not None:
        conn.commit()
        return IndexReport(repo_name, commit, existing, 0, 0, 0, 0, 0, 0,
                           time.perf_counter() - t0, already_indexed=True)

    listing = list_python_files(repo_path, commit)
    keep = {p: v for p, v in listing.items() if v[1] <= MAX_FILE_BYTES}
    skipped = len(listing) - len(keep)
    known = store.known_versions(conn, rid, ((p, sha) for p, (sha, _) in keep.items()))

    todo = [(p, sha) for p, (sha, _) in keep.items() if (p, sha) not in known]
    by_sha: dict[str, list[str]] = {}
    for p, sha in todo:
        by_sha.setdefault(sha, []).append(p)   # identical files at several paths: read once

    files: dict[str, int] = {}
    parse_errors = symbols = 0
    for sha, data in read_blobs(repo_path, list(by_sha)):
        for path in by_sha[sha]:
            pf = parse_file(path, data)
            parse_errors += pf.error
            symbols += len(pf.symbols)
            files[path] = store.insert_file_version(conn, rid, sha, pf)
    for (p, _sha), fv in known.items():
        files[p] = fv

    snap = store.create_snapshot(conn, rid, commit, files)
    conn.commit()
    return IndexReport(repo=repo_name, commit=commit, snapshot_id=snap, files=len(files),
                       parsed=len(todo), reused=len(known), skipped=skipped,
                       parse_errors=parse_errors, symbols=symbols,
                       seconds=time.perf_counter() - t0)
