"""Indexer tests against a throwaway git repo. Needs Postgres (docker compose up -d)."""
from __future__ import annotations

import os
import subprocess
import uuid
from pathlib import Path

import psycopg
import pytest

from reposcope import store
from reposcope.indexer import index_commit
from reposcope.text import split_identifier

pytestmark = pytest.mark.db


def _db_available() -> bool:
    try:
        with psycopg.connect(store.dsn(), connect_timeout=2):
            return True
    except psycopg.OperationalError:
        return False


@pytest.fixture
def conn():
    if not _db_available():
        pytest.skip("Postgres not running (docker compose up -d)")
    with psycopg.connect(store.dsn()) as c:
        yield c


def git(repo: Path, *args: str) -> str:
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
           "GIT_COMMITTER_EMAIL": "t@t"}
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True,
                          env=env).stdout.strip()


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    r = tmp_path / "demo"
    (r / "pkg").mkdir(parents=True)
    git(r, "init", "-q")
    (r / "pkg" / "__init__.py").write_text("")
    (r / "pkg" / "a.py").write_text("from .b import helper\n\ndef run():\n    return helper()\n")
    (r / "pkg" / "b.py").write_text("def helper():\n    return 1\n\nclass QuerySet:\n"
                                    "    def bulkCreate(self):\n        return helper()\n")
    (r / "README.md").write_text("not python")
    git(r, "add", ".")
    git(r, "commit", "-qm", "one")
    return r


def test_split_identifier():
    assert split_identifier("bulkCreate") == ["bulk", "create"]
    assert split_identifier("HTTPServer_v2") == ["http", "server", "v", "2"]
    assert split_identifier("bulk_create") == ["bulk", "create"]


def test_index_then_incremental(conn, repo: Path):
    name = f"demo-{uuid.uuid4().hex[:8]}"
    first = index_commit(conn, repo, "HEAD", name)
    assert first.files == 3 and first.parsed == 3 and first.reused == 0

    again = index_commit(conn, repo, "HEAD", name)
    assert again.already_indexed

    (repo / "pkg" / "a.py").write_text("from .b import helper\n\ndef run():\n    return helper() + 1\n")
    git(repo, "commit", "-qam", "two")
    second = index_commit(conn, repo, "HEAD", name)
    assert second.parsed == 1 and second.reused == 2 and second.files == 3

    hits = store.search(conn, second.snapshot_id, "bulk create on a queryset")
    # the class text lists member signatures, so class and method both match; which should rank
    # first is decided by the SWE-bench eval in week 2, not by this test
    assert {h.qualname for h in hits[:2]} == {"pkg.b.QuerySet.bulkCreate", "pkg.b.QuerySet"}

    callers = {n.qualname for n in store.callers(conn, second.snapshot_id, "pkg.b.helper")}
    assert {"pkg.a.run", "pkg.b.QuerySet.bulkCreate"} <= callers
    callees = store.callees(conn, second.snapshot_id, "pkg.a.run")
    assert [(n.qualname, n.resolution) for n in callees] == [("pkg.b.helper", "exact")]

    # the first snapshot is untouched by the second commit
    old = {h.qualname for h in store.search(conn, first.snapshot_id, "run")}
    assert "pkg.a.run" in old


def test_vectors_from_another_encoder_count_as_missing(conn, repo: Path):
    from reposcope.retrieval import embed  # no model load: only the bookkeeping is tested

    snap = index_commit(conn, repo, "HEAD", f"demo-{uuid.uuid4().hex[:8]}").snapshot_id
    total = sum(embed.pending_count(conn, snap))
    assert embed.pending_count(conn, snap) == (total, 0)

    ids_sql = ("SELECT s.id FROM snapshot_files sf JOIN symbols s "
               "ON s.file_version_id = sf.file_version_id WHERE sf.snapshot_id = %s")
    zero = "[" + ",".join(["0"] * store.EMBED_DIM) + "]"
    conn.execute(f"UPDATE symbols SET embedding = %s::vector, embed_model = %s WHERE id IN ({ids_sql})",
                 (zero, embed.EMBED_TAG, snap))
    assert embed.pending_count(conn, snap) == (0, total)

    # one vector made by a different model/setting is stale: it must be re-embedded, not mixed in
    conn.execute(f"UPDATE symbols SET embed_model = 'some-other-model' WHERE id = ({ids_sql} LIMIT 1)",
                 (snap,))
    assert embed.pending_count(conn, snap) == (1, total - 1)
    conn.rollback()
