"""bm25v2: scoring helpers (pure) and the SQL ranking against a throwaway repo (needs Postgres)."""
from __future__ import annotations

import math
import os
import subprocess
import uuid
from pathlib import Path

import psycopg
import pytest

from reposcope import store
from reposcope.indexer import index_commit
from reposcope.retrieval import REGISTRY
from reposcope.retrieval.bm25v2 import VARIANTS, BM25V2Retriever, idf, path_scores
from reposcope.retrieval.query import LexicalQuery


def test_variants_registered_and_baseline_kept() -> None:
    assert {"bm25", "bm25v2", "bm25v2-notests", "bm25v2-plain", "bm25v2-lean", "bm25v2-ident",
            "bm25v2-plain-notests", "hybridv2", "hybridv2-notests", "dense-notests"} <= set(REGISTRY)
    assert REGISTRY["bm25v2-notests"]().name == "bm25v2-notests"


def test_ladder_adds_one_change_per_step() -> None:
    plain, lean, ident, full, notests = (VARIANTS[n] for n in
                                         ["bm25v2-plain", "bm25v2-lean", "bm25v2-ident", "bm25v2",
                                          "bm25v2-notests"])
    assert not (plain.lean_classes or plain.identifiers or plain.path_field or plain.exclude_tests)
    assert lean.lean_classes and not lean.identifiers
    assert ident.identifiers and not ident.path_field
    assert full.path_field and not full.exclude_tests
    assert notests.exclude_tests


def test_idf_positive_and_decreasing() -> None:
    assert idf(100, 1) > idf(100, 10) > idf(100, 90) > 0
    assert idf(100, 100) > 0          # Lucene variant: never negative
    assert idf(10, 0) == pytest.approx(math.log(1 + 10.5 / 0.5))


def bm25_norm(length: int, avg: float, k1: float = 1.2, b: float = 0.75) -> float:
    return (k1 + 1) / (1 + k1 * (1 - b + b * length / avg))


def test_path_scores_term_field_and_explicit_mentions() -> None:
    paths = ["django/core/management/commands/sqlmigrate.py",   # 5 tokens
             "django/core/management/commands/migrate.py",      # 5
             "django/db/models/query.py",                       # 4
             "django/db/models/sql/query.py"]                   # 5
    q = LexicalQuery({"sqlmigrate": 2.0, "django": 1.0}, (), ("site-packages/django/db/models/query.py",))
    s = path_scores(paths, q, path_weight=1.0, explicit_weight=2.0)
    n, avg = len(paths), 19 / 4
    assert s[paths[0]] == pytest.approx((2.0 * idf(n, 1) + idf(n, n)) * bm25_norm(5, avg))
    assert s[paths[1]] == pytest.approx(idf(n, n) * bm25_norm(5, avg))   # only the ubiquitous "django"
    assert s[paths[2]] == pytest.approx(idf(n, n) * bm25_norm(4, avg) + 2.0 * math.log(1 + n / 1))
    assert s[paths[3]] == pytest.approx(idf(n, n) * bm25_norm(5, avg))   # not the mentioned file


def test_path_field_is_length_normalised() -> None:
    short, long_ = "pkg/compiler.py", "tests/a/b/c/d/compiler_extra_things.py"
    s = path_scores([short, long_], LexicalQuery({"compiler": 1.0}, (), ()), 1.0, 0.0)
    assert s[short] > s[long_] > 0


def test_path_scores_bare_filename_reward_is_shared() -> None:
    paths = ["a/models.py", "b/models.py", "c/views.py"]
    s = path_scores(paths, LexicalQuery({}, (), ("models.py",)), 1.0, 2.0)
    assert s == {"a/models.py": pytest.approx(2.0 * math.log(1 + 3 / 2)),
                 "b/models.py": pytest.approx(2.0 * math.log(1 + 3 / 2))}
    assert path_scores([], LexicalQuery({"x": 1.0}, (), ()), 1.0, 1.0) == {}


# ---- integration ------------------------------------------------------------------------------
def git(repo: Path, *args: str) -> None:
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
           "GIT_COMMITTER_EMAIL": "t@t"}
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, env=env)


@pytest.fixture
def snap(tmp_path: Path):
    try:
        conn = psycopg.connect(store.dsn(), connect_timeout=2)
    except psycopg.OperationalError:
        pytest.skip("Postgres not running (docker compose up -d)")
    r = tmp_path / "shop"
    (r / "shop").mkdir(parents=True)
    (r / "tests").mkdir()
    git(r, "init", "-q")
    (r / "shop" / "__init__.py").write_text("")
    (r / "shop" / "orders.py").write_text(
        "class OrderQuery:\n"
        '    """Build order lookups."""\n'
        "    def bulk_create(self, orders):\n        return self.insert(orders)\n"
        "    def refund(self, order):\n        return order\n")
    (r / "shop" / "pricing.py").write_text(
        "def apply_discount(price, discount):\n"
        '    """Discount a price; discount is a fraction."""\n'
        "    return price * (1 - discount)\n")
    (r / "shop" / "notify.py").write_text(
        "def send_receipt(order, mailer):\n    return mailer.send(order)\n")
    # a fat test class whose member signatures mention everything
    members = "".join(f"    def test_bulk_create_discount_refund_{i}(self):\n        pass\n"
                      for i in range(40))
    (r / "tests" / "test_everything.py").write_text(f"class EverythingTests:\n{members}")
    git(r, "add", ".")
    git(r, "commit", "-qm", "one")
    with conn:
        rep = index_commit(conn, r, "HEAD", f"t{uuid.uuid4().hex[:8]}/shop")
        yield conn, rep.snapshot_id
    conn.close()


@pytest.mark.db
def test_indexer_fills_lean_tsv_for_classes_only(snap) -> None:
    conn, sid = snap
    rows = dict(conn.execute(
        "SELECT s.qualname, s.lean_tsv::text FROM snapshot_files sf JOIN symbols s "
        "ON s.file_version_id = sf.file_version_id WHERE sf.snapshot_id = %s", (sid,)).fetchall())
    lean = rows["tests.test_everything.EverythingTests"]
    assert lean is not None and "refund" not in lean           # member names are not in it
    assert "everything" in lean                                 # identifier-split class name is
    assert rows["shop.orders.OrderQuery"] is not None
    assert rows["shop.pricing.apply_discount"] is None          # functions keep using tsv


@pytest.mark.db
def test_backfill_restores_lean_tsv(snap) -> None:
    conn, sid = snap
    ids = ("SELECT s.id FROM snapshot_files sf JOIN symbols s ON s.file_version_id = sf.file_version_id "
           "WHERE sf.snapshot_id = %s AND s.kind = 'class'")
    before = conn.execute(f"SELECT id, lean_tsv::text FROM symbols WHERE id IN ({ids}) ORDER BY id",
                          (sid,)).fetchall()
    conn.execute(f"UPDATE symbols SET lean_tsv = NULL WHERE id IN ({ids})", (sid,))
    assert store.backfill_lean_tsv(conn, sid) == len(before) == 2
    after = conn.execute(f"SELECT id, lean_tsv::text FROM symbols WHERE id IN ({ids}) ORDER BY id",
                         (sid,)).fetchall()
    assert after == before
    assert store.backfill_lean_tsv(conn, sid) == 0
    conn.rollback()


def ranked(conn: psycopg.Connection, sid: int, name: str, query: str) -> list[str]:
    return [h.qualname for h in REGISTRY[name]().retrieve(conn, sid, query, k=10)]


@pytest.mark.db
def test_fat_test_class_wins_without_lean_text_and_loses_with_it(snap) -> None:
    conn, sid = snap
    query = "bulk create with a discount and a refund"
    assert ranked(conn, sid, "bm25v2-plain", query)[0] == "tests.test_everything.EverythingTests"
    lean = ranked(conn, sid, "bm25v2-lean", query)
    assert lean[0] != "tests.test_everything.EverythingTests"


@pytest.mark.db
def test_notests_never_returns_test_files(snap) -> None:
    conn, sid = snap
    hits = REGISTRY["bm25v2-notests"]().retrieve(conn, sid, "bulk create discount refund test", k=50)
    assert hits and all(not h.path.startswith("tests/") for h in hits)
    with_tests = REGISTRY["bm25v2"]().retrieve(conn, sid, "bulk create discount refund test", k=50)
    assert any(h.path.startswith("tests/") for h in with_tests)


@pytest.mark.db
def test_named_identifier_and_mentioned_path_rank_first(snap) -> None:
    conn, sid = snap
    # prose shares words with pricing.py, but the issue names `send_receipt`
    q = "the price discount fraction is wrong when `send_receipt` runs"
    assert ranked(conn, sid, "bm25v2", q)[0] == "shop.notify.send_receipt"
    # a traceback frame pointing at shop/orders.py lifts that file
    tb = 'price discount fraction\n  File "/site-packages/shop/orders.py", line 4, in refund\n'
    assert ranked(conn, sid, "bm25v2", tb)[0].startswith("shop.orders")
    # scores are descending and the result is deterministic
    r = BM25V2Retriever(VARIANTS["bm25v2"])
    a, b = r.retrieve(conn, sid, q, k=10), r.retrieve(conn, sid, q, k=10)
    assert a == b and [h.score for h in a] == sorted((h.score for h in a), reverse=True)


@pytest.mark.db
def test_empty_or_unmatched_query(snap) -> None:
    conn, sid = snap
    assert REGISTRY["bm25v2"]().retrieve(conn, sid, "   ", k=5) == []
    assert REGISTRY["bm25v2"]().retrieve(conn, sid, "zzzqqq xxyyzz", k=5) == []
