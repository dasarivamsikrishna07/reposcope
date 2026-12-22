from collections import Counter

import pytest

from reposcope.bench import gold_locations, load_instances, parse_diff


def _diff(*lines: str) -> str:
    return "\n".join(lines) + "\n"


MULTI = _diff(
    "diff --git a/pkg/core.py b/pkg/core.py",
    "index 1111111..2222222 100644",
    "--- a/pkg/core.py",
    "+++ b/pkg/core.py",
    "@@ -10,7 +10,7 @@ class Engine:",
    "     def run(self, x):",
    "         y = x + 1",
    "-        return y",
    "+        return y * 2",
    " ",
    "     def stop(self):",
    "         pass",
    "@@ -40,3 +40,4 @@ def helper(a):",
    "     b = a",
    "     return b",
    "+",
    "diff --git a/pkg/util.py b/pkg/util.py",
    "--- a/pkg/util.py",
    "+++ b/pkg/util.py",
    "@@ -1,3 +1,3 @@",
    "-import os",
    "+import sys",
    " ",
    " X = 1",
)

NEW_FILE = _diff(
    "diff --git a/pkg/new.py b/pkg/new.py",
    "new file mode 100644",
    "index 0000000..e69de29",
    "--- /dev/null",
    "+++ b/pkg/new.py",
    "@@ -0,0 +1,2 @@",
    "+def fresh():",
    "+    return 1",
)

DELETED = _diff(
    "diff --git a/pkg/old.py b/pkg/old.py",
    "deleted file mode 100644",
    "index e69de29..0000000",
    "--- a/pkg/old.py",
    "+++ /dev/null",
    "@@ -1,2 +0,0 @@",
    "-def gone():",
    "-    return 0",
)

RENAMED = _diff(
    "diff --git a/pkg/a.py b/pkg/b.py",
    "similarity index 90%",
    "rename from pkg/a.py",
    "rename to pkg/b.py",
    "index 1111111..2222222 100644",
    "--- a/pkg/a.py",
    "+++ b/pkg/b.py",
    "@@ -1,2 +1,2 @@",
    " def f():",
    "-    return 1",
    "+    return 2",
    "diff --git a/pkg/c.py b/pkg/d.py",
    "similarity index 100%",
    "rename from pkg/c.py",
    "rename to pkg/d.py",
)


def test_multi_file_fallback() -> None:
    gold = gold_locations(MULTI)
    assert gold.files == {"pkg/core.py", "pkg/util.py"}
    assert gold.functions == {"pkg/core.py::Engine.run", "pkg/core.py::helper"}
    core, util = gold.changes
    assert core.status == "modified"
    assert core.changed_lines == {12, 41}  # removed line 12; insertion after old line 41
    assert util.changed_lines == {1}


def test_symbols_for_overrides_fallback() -> None:
    syms = {
        "pkg/core.py": [
            ("Engine", 9, 20),
            ("Engine.run", 10, 12),
            ("Engine.stop", 14, 15),
            ("helper", 39, 41),
        ],
        "pkg/util.py": [("unrelated", 50, 60)],
    }
    gold = gold_locations(MULTI, symbols_for=lambda p: syms.get(p, []))
    assert gold.functions == {"pkg/core.py::Engine.run", "pkg/core.py::helper"}


def test_new_file_has_file_but_no_function() -> None:
    gold = gold_locations(NEW_FILE)
    assert gold.files == {"pkg/new.py"}
    assert gold.functions == frozenset()
    assert gold.changes[0].status == "added"
    assert gold.changes[0].changed_lines == frozenset()


def test_deleted_file() -> None:
    gold = gold_locations(DELETED)
    assert gold.files == {"pkg/old.py"}
    assert gold.functions == {"pkg/old.py::gone"}
    assert gold.changes[0].status == "deleted"
    assert gold.changes[0].changed_lines == {1, 2}


def test_renamed_uses_original_path() -> None:
    changes = parse_diff(RENAMED)
    assert [(c.path, c.new_path, c.status) for c in changes] == [
        ("pkg/a.py", "pkg/b.py", "renamed"),
        ("pkg/c.py", "pkg/d.py", "renamed"),
    ]
    gold = gold_locations(RENAMED)
    assert gold.files == {"pkg/a.py", "pkg/c.py"}
    assert gold.functions == {"pkg/a.py::f"}


def test_non_python_file_and_dash_lines_inside_hunk() -> None:
    patch = _diff(
        "diff --git a/db/schema.sql b/db/schema.sql",
        "--- a/db/schema.sql",
        "+++ b/db/schema.sql",
        "@@ -3,2 +3,1 @@",
        "--- old comment",
        "+++ new comment",
        " SELECT 1;",
    )
    gold = gold_locations(patch)
    assert gold.files == {"db/schema.sql"}
    (ch,) = gold.changes
    assert ch.path == "db/schema.sql" and ch.new_path == "db/schema.sql"
    assert ch.changed_lines == {3}


def test_fallback_tracks_scope_inside_hunk_and_is_approximate() -> None:
    patch = _diff(
        "diff --git a/m.py b/m.py",
        "--- a/m.py",
        "+++ b/m.py",
        "@@ -20,8 +20,8 @@     def method(self):",
        "         return 1",
        " ",
        " ",
        " def top():",
        "-    return 2",
        "+    return 3",
        " ",
        " class K:",
        "     def inner(self):",
        "-        pass",
        "+        return None",
    )
    gold = gold_locations(patch)
    # header shows only the method, so no class prefix is known for it; nothing changed there anyway
    assert gold.functions == {"m.py::top", "m.py::K.inner"}


@pytest.mark.network
def test_download_swebench_lite() -> None:
    insts = load_instances()
    assert len(insts) == 300
    repos = Counter(i.repo for i in insts)
    assert len(repos) == 12
    assert len({i.instance_id for i in insts}) == 300
    assert all(gold_locations(i.patch).files for i in insts)
    django = load_instances(["django/django"])
    assert len(django) == repos["django/django"]
