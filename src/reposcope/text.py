"""Make code identifiers searchable by full-text search.

Postgres' text parser keeps `bulkCreate` as one token, so a query for "bulk create" misses it.
We store an extra search text where every identifier also appears split into its parts:
`QuerySet.bulk_create` -> `QuerySet.bulk_create queryset query set bulk create`.
"""
from __future__ import annotations

import re

_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_CAMEL = re.compile(r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z]+|[A-Z]+|\d+")


def split_identifier(ident: str) -> list[str]:
    parts: list[str] = []
    for piece in ident.split("_"):
        parts.extend(m.group(0).lower() for m in _CAMEL.finditer(piece))
    return [p for p in parts if p]


def search_text(*fields: str) -> str:
    text = " ".join(f for f in fields if f)
    extra: list[str] = []
    seen: set[str] = set()
    for m in _IDENT.finditer(text):
        ident = m.group(0)
        if ident in seen:
            continue
        seen.add(ident)
        parts = split_identifier(ident)
        if len(parts) > 1:
            extra.append(ident.lower())
            extra.extend(parts)
    return text + "\n" + " ".join(extra)
