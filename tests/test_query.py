"""Issue text -> identifiers, paths and weighted query terms (pure, no database)."""
from __future__ import annotations

import pytest

from reposcope.retrieval.query import (
    build_query,
    extract_identifiers,
    normalise_path,
    path_matches,
    path_stem,
    path_tokens,
    terms_of,
)


def names(text: str) -> list[str]:
    return list(extract_identifiers(text).names)


def test_camel_snake_dotted_and_calls() -> None:
    text = ("SQLCompiler.get_order_by() drops ordering_parts when QuerySet is sliced, "
            "and HttpResponse fails. Then call sqlmigrate(app) with FILE_UPLOAD_PERMISSIONS set.")
    got = names(text)
    for want in ["SQLCompiler", "get_order_by", "ordering_parts", "QuerySet", "HttpResponse",
                 "sqlmigrate", "FILE_UPLOAD_PERMISSIONS"]:
        assert want in got
    # sentence-case words, plain prose and bare acronyms are not identifiers
    for prose in ["Then", "drops", "when", "fails", "and", "set"]:
        assert prose not in got


def test_dotted_components_are_identifiers_but_abbreviations_are_not() -> None:
    got = names("Subclass models.Model, e.g. via django.db; i.e. it breaks.")
    assert {"models", "Model", "django", "db"} <= set(got)
    assert not {"e", "g", "i"} & set(got)


def test_backticks_make_any_word_an_identifier() -> None:
    got = names("The `sqlmigrate` command and `output` option; plain sqlmigrate is not code here")
    assert got[:2] == ["sqlmigrate", "output"]


def test_keywords_and_common_builtins_are_dropped() -> None:
    got = names("`self.save()` returns `None`; `print(len(x))` and `isinstance(a, B)`")
    assert "save" in got
    for kw in ["self", "None", "print", "len", "isinstance"]:
        assert kw not in got


def test_traceback_frames_give_path_and_function() -> None:
    text = ('Traceback (most recent call last):\n'
            '  File "/venv/lib/python3.8/site-packages/django/db/models/query.py", line 474, in bulk_create\n'
            '    self._batched_insert(objs)\n'
            '  File "/home/me/app/views.py", line 9, in <module>\n')
    ids = extract_identifiers(text)
    assert "bulk_create" in ids.names and "_batched_insert" in ids.names
    assert "<module>" not in ids.names and "module" not in ids.names
    assert ids.paths[:2] == ("venv/lib/python3.8/site-packages/django/db/models/query.py",
                             "home/me/app/views.py")


def test_paths_are_not_read_as_dotted_names_and_urls_are_ignored() -> None:
    ids = extract_identifiers("Edit django/conf/global_settings.py, see https://docs.djangoproject.com/en/x.py")
    assert ids.paths == ("django/conf/global_settings.py",)
    assert "py" not in ids.names and "djangoproject" not in ids.names


def test_windows_paths_are_normalised() -> None:
    assert normalise_path(r"C:\proj\src\_pytest\python.py") == "proj/src/_pytest/python.py"
    assert normalise_path("./a//b.py") == "a/b.py"
    assert extract_identifiers(r"in C:\proj\pkg\mod.py it fails").paths == ("proj/pkg/mod.py",)


def test_names_are_deduplicated_in_first_seen_order() -> None:
    assert names("`b_x` then `a_y` then `b_x` again") == ["b_x", "a_y"]


@pytest.mark.parametrize(("snapshot", "mentioned", "match"), [
    ("django/db/models/query.py", "venv/site-packages/django/db/models/query.py", True),
    ("src/_pytest/python.py", "usr/lib/site-packages/_pytest/python.py", True),   # src/ layout
    ("django/db/models/query.py", "query.py", True),                              # bare file name
    ("django/db/models/query.py", "models/query.py", True),
    ("django/contrib/auth/models.py", "app/models.py", False),                    # reporter's project
    ("django/db/models/sql/query.py", "django/db/models/query.py", False),
    ("a.py", "", False),
])
def test_path_matches(snapshot: str, mentioned: str, match: bool) -> None:
    assert path_matches(snapshot, mentioned) is match


def test_path_tokens_and_stem() -> None:
    assert path_tokens("django/core/management/commands/sqlmigrate.py") == {
        "django", "core", "management", "commands", "sqlmigrate"}
    assert {"global", "settings"} <= path_tokens("django/conf/global_settings.py")
    assert "py" not in path_tokens("a/b.py")
    assert path_stem("django/conf/global_settings.py") == "global_settings"


def test_terms_of_matches_baseline_tokenizer() -> None:
    assert terms_of("The QuerySet.bulk_create is broken") == [
        "queryset", "bulk", "create", "broken", "query", "set"]


def test_build_query_boosts_identifier_terms_and_puts_them_first() -> None:
    q = build_query("The query crashes in `sqlmigrate` for SQLCompiler objects", boost=3.0)
    assert q.terms["sqlmigrate"] == 3.0
    assert q.terms["sqlcompiler"] == 3.0 and q.terms["compiler"] == 3.0
    assert q.terms["crashes"] == 1.0 and q.terms["query"] == 1.0
    assert list(q.terms)[0] == "sqlmigrate"
    assert q.names == ("sqlmigrate", "SQLCompiler")


def test_build_query_boosts_mentioned_file_stems() -> None:
    q = build_query("see django/core/management/commands/sqlmigrate.py please")
    assert q.paths == ("django/core/management/commands/sqlmigrate.py",)
    assert q.terms["sqlmigrate"] == 2.0 and q.terms["please"] == 1.0


def test_build_query_without_identifiers_is_the_flat_baseline_term_set() -> None:
    text = "`SQLCompiler` breaks ordering"
    q = build_query(text, identifiers=False)
    assert set(q.terms) == set(terms_of(text)) and set(q.terms.values()) == {1.0}
    assert q.names == () and q.paths == ()


def test_term_cap_drops_prose_before_identifiers() -> None:
    prose = " ".join(f"word{i}" for i in range(50))
    q = build_query(f"{prose} `special_ident`", max_terms=5)
    assert len(q.terms) == 5
    assert {"special", "ident"} <= set(q.terms)


def test_empty_text() -> None:
    q = build_query("   ")
    assert q.terms == {} and q.names == () and q.paths == ()
