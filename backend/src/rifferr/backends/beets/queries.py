"""Query strings for beets: split and parse them as beets does, and ``match_spans``
(BACKEND-15, F-CHOICE-SCOPE CHOICE-SCOPE-6), which walks the query objects beets' own parser
built. Reads only the given text: no templates, no files."""

from __future__ import annotations

import shlex
from typing import Any

from beets.dbcore.query import (
    CollectionQuery,
    NotQuery,
    ParsingError,
    Query,
    RegexpQuery,
    SubstringQuery,
)
from beets.library import Album, Item
from beets.library.queries import parse_query_parts

from rifferr.backends.base import QueryError
from rifferr.core.snapshot import ItemSnapshot
from rifferr.core.spans import Span, merge, regex_spans, substring_spans


def split_words(query: str) -> list[str]:
    try:
        return shlex.split(query)  # beets' own query string rule
    except ValueError as exc:
        raise QueryError(f"invalid query {query!r}: {exc}") from exc


def parse_parts(parts: list[str], model: type[Item] | type[Album]) -> tuple[Any, Any]:
    try:
        return parse_query_parts(parts, model)
    except ParsingError as exc:  # also a bad value, e.g. ``year:abc``
        raise QueryError(str(exc)) from exc


def query_spans(query: Query, item: ItemSnapshot, field: str) -> list[Span]:
    """Merged spans of ``item``'s ``field`` text that ``query``'s regex and substring terms
    on that field matched. AND and OR parts all count; a negated part gives none."""
    text = item.fields.get(field)
    return merge(_walk(query, field, text)) if isinstance(text, str) else []


def _walk(query: Query, field: str, text: str) -> list[Span]:
    if isinstance(query, NotQuery):
        return []
    if isinstance(query, CollectionQuery):  # AndQuery, OrQuery
        return [s for sub in query.subqueries for s in _walk(sub, field, text)]
    if isinstance(query, RegexpQuery) and query.field_name == field:
        return regex_spans(query.pattern, text)
    if isinstance(query, SubstringQuery) and query.field_name == field:
        return substring_spans(query.pattern, text)
    return []
