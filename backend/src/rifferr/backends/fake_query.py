"""The FakeBackend query subset (BACKEND-6).

Supported query subset (beets semantics), space-separated terms are ANDed:

- ``field:value``  string fields: case-insensitive substring; list fields: any
  element; int/float fields: exact number or ``a..b`` range; bool fields:
  ``true``/``false`` (also ``1``/``0``, ``yes``/``no``)
- ``field::regex`` Python regex search, case-sensitive
- ``^term``        negation
- quoting with shell rules: ``'album:First EP'``

A term for a field the target doesn't have never matches (so ``^term`` does).
Bare terms without a field and beets' other query types are rejected with
``QueryError`` rather than approximated.
"""

from __future__ import annotations

import re
import shlex
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import cast

from pydantic import JsonValue

from rifferr.backends.base import QueryError
from rifferr.backends.coerce import FALSE_WORDS, TRUE_WORDS
from rifferr.core.changeset import QueryTerm
from rifferr.core.snapshot import AlbumSnapshot, FieldValue, ItemSnapshot
from rifferr.core.spans import merge, regex_spans, substring_spans


@dataclass(frozen=True)
class _Term:
    field: str
    pattern: str
    regex: bool
    negate: bool


_TERM = re.compile(r"^(?P<field>[A-Za-z_][A-Za-z0-9_]*)(?P<sep>::?)(?P<pattern>.*)$", re.S)


def parse_query(query: str) -> list[_Term]:
    try:
        tokens = shlex.split(query)
    except ValueError as exc:
        raise QueryError(f"invalid query {query!r}: {exc}") from exc
    terms: list[_Term] = []
    for token in tokens:
        negate = token.startswith("^")
        body = token[1:] if negate else token
        m = _TERM.match(body)
        if m is None:
            raise QueryError(
                f"FakeBackend supports only 'field:value' and 'field::regex' terms, got {token!r}"
            )
        regex = m["sep"] == "::"
        if regex:
            try:
                re.compile(m["pattern"])
            except re.error as exc:
                raise QueryError(f"invalid regex in {token!r}: {exc}") from exc
        terms.append(_Term(m["field"], m["pattern"], regex, negate))
    return terms


def explain_query(
    query: str, album: AlbumSnapshot, matches: Callable[[str, AlbumSnapshot], bool]
) -> list[QueryTerm]:
    out: list[QueryTerm] = []
    for word in shlex.split(query):
        (term,) = parse_query(shlex.quote(word))
        out.append(
            QueryTerm(
                term=word,
                fields=[term.field],
                values={term.field: cast(JsonValue, album.fields.get(term.field))},
                matched=matches(shlex.quote(word), album),
            )
        )
    return out


def matches_all(terms: list[_Term], env: Mapping[str, FieldValue]) -> bool:
    return all(_term_matches(t, env) != t.negate for t in terms)


def _term_matches(term: _Term, env: Mapping[str, FieldValue]) -> bool:
    value = env.get(term.field)
    if value is None:
        return False
    if term.regex:
        values = value if isinstance(value, list) else [render(value)]
        return any(re.search(term.pattern, v) for v in values)
    if isinstance(value, bool):
        word = term.pattern.lower()
        if word in TRUE_WORDS:
            return value
        if word in FALSE_WORDS:
            return not value
        return False
    if isinstance(value, int | float):
        return _numeric_match(term, value)
    needle = term.pattern.lower()
    if isinstance(value, list):
        return any(needle in v.lower() for v in value)
    return needle in value.lower()


def _numeric_match(term: _Term, value: float) -> bool:
    try:
        if ".." in term.pattern:
            low, high = term.pattern.split("..", 1)
            return (not low or value >= float(low)) and (not high or value <= float(high))
        return value == float(term.pattern)
    except ValueError as exc:
        raise QueryError(f"{term.field}: {term.pattern!r} is not a number") from exc


def query_spans(query: str, item: ItemSnapshot, field: str) -> list[tuple[int, int]]:
    """BACKEND-15 (CHOICE-SCOPE-6): positive regex and substring terms on ``field``."""
    text = item.fields.get(field)
    if not isinstance(text, str):
        return []
    terms = [t for t in parse_query(query) if not t.negate and t.field == field]
    return merge(
        s for t in terms for s in (regex_spans if t.regex else substring_spans)(t.pattern, text)
    )


def render(value: FieldValue) -> str:
    if value is None:
        return ""
    if isinstance(value, list):
        return "; ".join(value)
    return str(value)
