"""The test-file prior: Python and SQL must agree on what a test file is."""
from __future__ import annotations

import os
import subprocess
import uuid
from pathlib import Path

import psycopg
import pytest

from reposcope import store
from reposcope.indexer import index_commit
from reposcope.retrieval import embed
from reposcope.retrieval.filters import TEST_PATH_PATTERN, is_test_path

TEST_FILES = [
    "tests/queries/tests.py",            # django suite
    "tests/test_basic.py",               # flask / requests
    "testing/python/collect.py",         # pytest's own suite
    "pkg/sub/tests/helpers.py",
    "pkg/test_utils.py",
    "pkg/utils_test.py",
    "pkg/views_tests.py",
    "pkg/tests.py",
    "conftest.py",
    "src/pkg/conftest.py",
]
LIBRARY_FILES = [
    "django/test/testcases.py",          # django.test is library code that gold patches edit
    "django/test/utils.py",
    "src/_pytest/pytester.py",
    "src/_pytest/python.py",
    "numpy/testing/_private/utils.py",   # a nested testing/ package is library code too
    "django/db/models/query.py",
    "pkg/contest.py",
    "pkg/attestation.py",
    "pkg/latest_tests_runner.py",
    "requests/sessions.py",
]


@pytest.mark.parametrize("path", TEST_FILES)
def test_test_files(path: str) -> None:
    assert is_test_path(path)


@pytest.mark.parametrize("path", LIBRARY_FILES)
def test_library_files(path: str) -> None:
    assert not is_test_path(path)


def test_backslashes() -> None:
    assert is_test_path("tests\\queries\\tests.py")


@pytest.mark.db
def test_sql_and_python_agree() -> None:
    try:
        conn = psycopg.connect(store.dsn(), connect_timeout=2)
    except psycopg.OperationalError:
        pytest.skip("Postgres not running (docker compose up -d)")
    with conn:
        paths = TEST_FILES + LIBRARY_FILES
        rows = conn.execute("SELECT p, p ~ %s FROM unnest(%s::text[]) AS p",
                            (TEST_PATH_PATTERN, paths)).fetchall()
    assert {p: bool(m) for p, m in rows} == {p: is_test_path(p) for p in paths}


@pytest.mark.db
def test_embedding_bookkeeping_can_skip_test_files(tmp_path: Path) -> None:
    """dense-notests only needs non-test symbols embedded (no model is loaded here)."""
    try:
        conn = psycopg.connect(store.dsn(), connect_timeout=2)
    except psycopg.OperationalError:
        pytest.skip("Postgres not running (docker compose up -d)")
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
           "GIT_COMMITTER_EMAIL": "t@t"}
    r = tmp_path / "proj"
    (r / "tests").mkdir(parents=True)
    (r / "lib.py").write_text("def f():\n    return 1\n")
    (r / "tests" / "test_lib.py").write_text("def test_f():\n    pass\n\ndef test_g():\n    pass\n")
    for args in (["init", "-q"], ["add", "."], ["commit", "-qm", "one"]):
        subprocess.run(["git", "-C", str(r), *args], check=True, capture_output=True, env=env)
    with conn:
        snap = index_commit(conn, r, "HEAD", f"t{uuid.uuid4().hex[:8]}/proj").snapshot_id
        # lib.py: module + f; tests/test_lib.py: module + two functions
        assert embed.pending_count(conn, snap) == (5, 0)
        assert embed.pending_count(conn, snap, exclude_tests=True) == (2, 0)
    conn.close()
