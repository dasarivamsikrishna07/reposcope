"""Path priors shared by retrievers: which files are part of a repository's test suite.

SWE-bench gold patches only edit non-test code (the test changes live in a separate `test_patch`),
so excluding the test suite from the candidate set is a legitimate prior, and Agentless and other
localization systems apply it too. It stays an explicit retriever option (`exclude_tests`, the
`-notests` retriever names) so the effect is measured, not hidden: see results/bm25v2/notes.md.

What counts as a test file:
  * any path segment named ``tests``           (django ``tests/``, flask and requests ``tests/``)
  * a top-level ``testing/`` directory          (pytest's own suite)
  * ``test_*.py``, ``*_test.py``, ``*_tests.py``, ``tests.py``, ``conftest.py``

What deliberately does NOT count: a package named ``test`` (``django/test/`` is library code that
gold patches do edit) and a nested ``testing`` package (``numpy/testing/`` is library code too).
Checked against every SWE-bench Lite gold patch: none touches a path this pattern matches.

The pattern is written in the regex subset shared by Python ``re`` and Postgres ARE (``~``), so the
SQL filter and :func:`is_test_path` cannot drift apart; a db test checks they agree.
"""
from __future__ import annotations

import re

TEST_PATH_PATTERN = r"(^|/)tests/|^testing/|(^|/)(test_[^/]*|[^/]*_tests?|tests|conftest)\.py$"
_TEST_PATH = re.compile(TEST_PATH_PATTERN)


def is_test_path(path: str) -> bool:
    return _TEST_PATH.search(path.replace("\\", "/")) is not None


def not_test_sql(column: str) -> str:
    """SQL predicate excluding test files; bind TEST_PATH_PATTERN as the ``%(test_rx)s`` parameter."""
    return f"{column} !~ %(test_rx)s"
