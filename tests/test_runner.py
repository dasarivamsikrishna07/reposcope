"""End-to-end eval runner test: tiny git repo + fake SWE-bench instances. Needs Postgres."""
from __future__ import annotations

import json
import os
import subprocess
import uuid
from pathlib import Path

import psycopg
import pytest

from reposcope import store
from reposcope.bench import swebench
from reposcope.bench.swebench import Instance
from reposcope.eval import runner

pytestmark = pytest.mark.db


def _db_available() -> bool:
    try:
        with psycopg.connect(store.dsn(), connect_timeout=2):
            return True
    except psycopg.OperationalError:
        return False


def git(repo: Path, *args: str) -> str:
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
           "GIT_COMMITTER_EMAIL": "t@t"}
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True,
                          env=env).stdout.strip()


PATCH = """diff --git a/shop/orders.py b/shop/orders.py
--- a/shop/orders.py
+++ b/shop/orders.py
@@ -4,4 +4,4 @@ def helper():
 class Invoice:
     def total_price(self, items):
-        return sum(items)
+        return sum(items) * 1.0
"""


def test_runner_end_to_end(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    if not _db_available():
        pytest.skip("Postgres not running (docker compose up -d)")
    owner = f"t{uuid.uuid4().hex[:8]}"
    repos_dir = tmp_path / "repos"
    repo = repos_dir / "shop"
    (repo / "shop").mkdir(parents=True)
    git(repo, "init", "-q")
    (repo / "shop" / "__init__.py").write_text("")
    (repo / "shop" / "orders.py").write_text(
        "def helper():\n    return 1\n\nclass Invoice:\n    def total_price(self, items):\n"
        "        return sum(items)\n")
    (repo / "shop" / "users.py").write_text("def login(name):\n    return name\n")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "one")
    c1 = git(repo, "rev-parse", "HEAD")
    (repo / "shop" / "users.py").write_text("def login(name):\n    return name.strip()\n")
    git(repo, "commit", "-qam", "two")
    c2 = git(repo, "rev-parse", "HEAD")

    def inst(i: int, commit: str) -> Instance:
        return Instance(f"{owner}__shop-{i}", f"{owner}/shop", commit,
                        "Invoice total price is wrong for integer items", PATCH, "", f"2020-01-0{i}", "1")

    # given out of order on purpose: the runner sorts by created_at
    monkeypatch.setattr(swebench, "load_instances", lambda repos=None: [inst(2, c2), inst(1, c1)])

    out = runner.run(["bm25"], repos=["shop"], run_id="t", results_dir=tmp_path / "results",
                     repos_dir=repos_dir, log=False)
    recs = [json.loads(line) for line in (out / "instances.jsonl").read_text().splitlines()]
    assert [r["instance_id"] for r in recs] == [f"{owner}__shop-1", f"{owner}__shop-2"]
    first, second = recs
    assert first["gold"] == {"files": ["shop/orders.py"],
                             "functions": ["shop/orders.py::shop.orders.Invoice.total_price"]}
    assert first["ranked_files"][0] == "shop/orders.py"
    assert "shop/orders.py::shop.orders.Invoice.total_price" in first["ranked_functions"][:2]
    # incremental indexing: second commit re-parses only users.py
    assert (first["index"]["parsed"], first["index"]["reused"]) == (3, 0)
    assert (second["index"]["parsed"], second["index"]["reused"]) == (1, 2)

    summary = json.loads((out / "summary.json").read_text())
    overall = summary["retrievers"]["bm25"]["overall"]
    assert overall["n"] == 2 and overall["file"]["acc@1"] == 1.0
    assert summary["indexing"][f"{owner}/shop"]["parsed"] == 4
    assert "| bm25 | **overall** | 2 |" in (out / "summary.md").read_text()

    # resume: nothing new is appended
    runner.run(["bm25"], repos=["shop"], run_id="t", results_dir=tmp_path / "results",
               repos_dir=repos_dir, log=False)
    assert len((out / "instances.jsonl").read_text().splitlines()) == 2


def test_unknown_retriever_rejected() -> None:
    with pytest.raises(KeyError):
        runner.run(["nope"], log=False)
