"""Command line: `reposcope index | search | callers | callees | stats`."""
from __future__ import annotations

from pathlib import Path

import psycopg
import typer
from rich.console import Console
from rich.table import Table

from . import store
from .indexer import index_commit

app = typer.Typer(add_completion=False, help="Graph-RAG code localization.")
console = Console()


@app.command()
def index(repo: Path, commit: str = "HEAD", name: str | None = None) -> None:
    """Index REPO (a local git clone) at COMMIT. Only files not seen before are parsed."""
    with store.connect() as conn:
        r = index_commit(conn, repo, commit, name)
    if r.already_indexed:
        console.print(f"[yellow]{r.repo}@{r.commit[:10]} already indexed (snapshot {r.snapshot_id})")
        return
    console.print(
        f"[green]{r.repo}@{r.commit[:10]}[/] snapshot {r.snapshot_id}: {r.files} files "
        f"({r.parsed} parsed, {r.reused} reused, {r.skipped} skipped, {r.parse_errors} with syntax errors), "
        f"{r.symbols} new symbols in {r.seconds:.1f}s")


def _snap(repo: str) -> tuple[psycopg.Connection, int]:
    conn = psycopg.connect(store.dsn())
    return conn, store.latest_snapshot(conn, repo)


@app.command()
def search(repo: str, query: str, limit: int = 10,
           retriever: str = typer.Option("bm25v2", help="any registered retriever: bm25, bm25v2, "
                                         "bm25v2-notests, dense, hybridv2, ...")) -> None:
    """Search symbols in the latest snapshot of REPO for QUERY (e.g. an issue's text)."""
    from .retrieval import REGISTRY

    if retriever not in REGISTRY:
        raise typer.BadParameter(f"unknown retriever {retriever!r}; registered: {sorted(REGISTRY)}")
    conn, snap = _snap(repo)
    with conn:
        hits = REGISTRY[retriever]().retrieve(conn, snap, query, limit)
    t = Table("score", "kind", "symbol", "location")
    for h in hits:
        t.add_row(f"{h.score:.3f}", h.kind, h.qualname, f"{h.path}:{h.start_line}")
    console.print(t)


def _neighbors(rows: list[store.Neighbor], title: str) -> None:
    t = Table("edge", "symbol", "path", "match", title=title)
    for n in rows:
        t.add_row(n.kind, n.qualname, n.path, n.resolution)
    console.print(t)


@app.command()
def callers(repo: str, qualname: str) -> None:
    """Who calls / inherits from QUALNAME."""
    conn, snap = _snap(repo)
    with conn:
        _neighbors(store.callers(conn, snap, qualname), f"callers of {qualname}")


@app.command()
def callees(repo: str, qualname: str) -> None:
    """What QUALNAME calls / inherits from."""
    conn, snap = _snap(repo)
    with conn:
        _neighbors(store.callees(conn, snap, qualname), f"callees of {qualname}")


@app.command()
def stats() -> None:
    """Rows per repo."""
    with store.connect() as conn:
        store.init_schema(conn)
        rows = store.stats(conn)
    t = Table("repo", "snapshots", "file versions", "symbols", "edges")
    for r in rows:
        t.add_row(*(str(x) for x in r))
    console.print(t)


if __name__ == "__main__":
    app()
