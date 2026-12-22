"""RRF fusion (pure, always runs) and dense/hybrid against Postgres + bge-small (RUN_EMBED=1)."""
from __future__ import annotations

import os
import subprocess
import uuid
from pathlib import Path

import psycopg
import pytest

from reposcope import store
from reposcope.indexer import index_commit
from reposcope.retrieval import REGISTRY
from reposcope.retrieval.base import RankedSymbol
from reposcope.retrieval.embed import embed_snapshot, pending_count, symbol_text
from reposcope.retrieval.hybrid import RRF_K, HybridRetriever, rrf_fuse


def sym(q: str, path: str = "m.py") -> RankedSymbol:
    return RankedSymbol(q, path, "function", 1, 2, 0.0)


class Fake:
    def __init__(self, name: str, ranking: list[RankedSymbol]) -> None:
        self.name = name
        self.ranking = ranking
        self.asked_k: int | None = None

    def retrieve(self, conn: psycopg.Connection, snapshot_id: int, query: str,
                 k: int = 50) -> list[RankedSymbol]:
        self.asked_k = k
        return self.ranking[:k]


def test_registered() -> None:
    assert {"bm25", "dense", "hybrid"} <= set(REGISTRY)


def test_rrf_scores_and_order() -> None:
    a = [sym("x"), sym("y"), sym("z")]
    b = [sym("y"), sym("w")]
    fused = rrf_fuse([a, b], k=10)
    assert [s.qualname for s in fused] == ["y", "x", "w", "z"]
    assert fused[0].score == pytest.approx(1 / (RRF_K + 2) + 1 / (RRF_K + 1))
    assert fused[1].score == pytest.approx(1 / (RRF_K + 1))


def test_rrf_agreement_beats_single_top_rank() -> None:
    # rank 3 in both lists outranks rank 1 in only one list: the point of fusion
    a = [sym("only_a"), sym("p"), sym("both")]
    b = [sym("only_b"), sym("q"), sym("both")]
    assert rrf_fuse([a, b])[0].qualname == "both"


def test_rrf_identity_is_path_and_qualname_and_dedups() -> None:
    a = [sym("f", "a.py"), sym("f", "a.py"), sym("f", "b.py")]
    fused = rrf_fuse([a])
    assert [(s.path, s.qualname) for s in fused] == [("a.py", "f"), ("b.py", "f")]
    assert fused[0].score == pytest.approx(1 / (RRF_K + 1))   # duplicate did not vote twice


def test_rrf_ties_break_by_best_rank_then_truncate() -> None:
    a = [sym("x"), sym("y")]
    b = [sym("y"), sym("x")]
    fused = rrf_fuse([a, b], k=1)
    assert len(fused) == 1 and fused[0].qualname == "x"   # equal scores, equal best rank -> by key


def test_hybrid_asks_candidate_depth() -> None:
    f1, f2 = Fake("a", [sym("x")]), Fake("b", [sym("x"), sym("y")])
    out = HybridRetriever([f1, f2], candidates=100).retrieve(None, 1, "q", k=5)  # type: ignore[arg-type]
    assert f1.asked_k == 100 and f2.asked_k == 100
    assert [s.qualname for s in out] == ["x", "y"]


def test_symbol_text_header_first_and_no_duplicate_signature() -> None:
    src = 'def run(x):\n    """Run it."""\n    return x\n'
    text = symbol_text("pkg/a.py", "pkg.a.run", "function", "def run(x)", "Run it.", src)
    assert text.startswith("pkg/a.py :: pkg.a.run (function)\n")
    assert text.count("Run it.") == 1


# ---- integration: Postgres + model ----------------------------------------------------------
needs_embed = pytest.mark.skipif(os.environ.get("RUN_EMBED") != "1",
                                 reason="downloads/loads bge-small; set RUN_EMBED=1")


def git(repo: Path, *args: str) -> None:
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
           "GIT_COMMITTER_EMAIL": "t@t"}
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, env=env)


@needs_embed
@pytest.mark.db
def test_dense_and_hybrid_end_to_end(tmp_path: Path) -> None:
    try:
        conn = psycopg.connect(store.dsn(), connect_timeout=2)
    except psycopg.OperationalError:
        pytest.skip("Postgres not running (docker compose up -d)")
    r = tmp_path / "demo"
    (r / "pkg").mkdir(parents=True)
    git(r, "init", "-q")
    (r / "pkg" / "mail.py").write_text(
        'def send_email(to, subject, body):\n    """Deliver a message over SMTP."""\n    return smtp(to)\n')
    (r / "pkg" / "geo.py").write_text(
        'def haversine(a, b):\n    """Great-circle distance between two coordinates."""\n    return 0\n')
    git(r, "add", ".")
    git(r, "commit", "-qm", "one")
    with conn:
        name = f"demo-{uuid.uuid4().hex[:8]}"
        first = index_commit(conn, r, "HEAD", name)
        rep = embed_snapshot(conn, first.snapshot_id)
        assert rep.embedded >= 2 and pending_count(conn, first.snapshot_id)[0] == 0

        hits = REGISTRY["dense"]().retrieve(conn, first.snapshot_id, "notify the user by mail", k=5)
        assert hits[0].qualname == "pkg.mail.send_email"
        assert -1.0 <= hits[-1].score <= hits[0].score <= 1.0

        # second commit changes one file: only its symbols are embedded again
        (r / "pkg" / "geo.py").write_text(
            'def haversine(a, b):\n    """Distance on a sphere."""\n    return 1\n')
        git(r, "commit", "-qam", "two")
        second = index_commit(conn, r, "HEAD", name)
        geo_symbols = conn.execute(
            "SELECT count(*) FROM snapshot_files sf JOIN symbols s ON s.file_version_id = sf.file_version_id "
            "WHERE sf.snapshot_id = %s AND sf.path = 'pkg/geo.py'", (second.snapshot_id,)).fetchone()
        assert geo_symbols is not None
        rep2 = embed_snapshot(conn, second.snapshot_id)
        assert rep2.embedded == geo_symbols[0] and rep2.already > 0

        fused = REGISTRY["hybrid"]().retrieve(conn, second.snapshot_id, "great circle distance", k=5)
        assert fused[0].qualname.startswith("pkg.geo")
    conn.close()
