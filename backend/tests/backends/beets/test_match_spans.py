"""C-BACKEND amendment (F-CHOICE-SCOPE CHOICE-SCOPE-6): ``BeetsBackend.match_spans``.
Contract tests: they pin the beets query objects ``spans.py`` walks (``RegexpQuery``,
``SubstringQuery``, ``OrQuery``, ``AndQuery``, ``NotQuery``) and their case rules."""

from __future__ import annotations

import pytest

from rifferr.backends.beets import BeetsBackend
from rifferr.core.snapshot import ItemSnapshot
from tests.backends.beets.conftest import BeetsEnv


def _item(title: str) -> ItemSnapshot:
    return ItemSnapshot(id="1", path="/x.flac", fields={"title": title, "track": 7})


@pytest.fixture
def backend(beets_env: BeetsEnv) -> BeetsBackend:
    return beets_env.backend()


@pytest.mark.parametrize(
    ("query", "title", "spans"),
    [
        # regex: as beets searches it; (?i) ignores case, \b whole words
        (r"'title::(?i)\bchristmas\b'", "Christmas in Prison", [(0, 9)]),
        ("title::Sleigh", "sleigh ride", []),  # regex is case-sensitive, like beets
        ("title::a", "banana", [(1, 2), (3, 4), (5, 6)]),
        # substring: ignores case, as beets' SubstringQuery does
        ("title:PRISON", "Christmas in Prison", [(13, 19)]),
        ("title:an", "Banana", [(1, 5)]),  # touching ranges join
        # OR: every alternative counts; overlapping ranges merge
        ("title::Christ , title:mas", "Christmas", [(0, 9)]),
        ("'title::(?i)xmas' , 'album::(?i)xmas'", "Xmas Eve", [(0, 4)]),
        # AND: each term on the field counts
        ("title:in title:prison", "Christmas in Prison", [(10, 12), (13, 19)]),
        # negated terms, other fields, numeric and exact terms produce none
        ("^title:prison", "Christmas", []),
        ("title:christmas ^title:prison", "Christmas", [(0, 9)]),
        ("album:christmas", "Christmas", []),
        ("track:7", "7", []),
        ("title:=Christmas", "Christmas", []),
        # empty regex matches are not spans
        ("title::^", "Christmas", []),
    ],
)
def test_BACKEND_15_CHOICE_SCOPE_6_match_spans_beets(
    backend: BeetsBackend, query: str, title: str, spans: list[tuple[int, int]]
) -> None:
    assert backend.match_spans(query, _item(title), "title") == spans


def test_BACKEND_15_CHOICE_SCOPE_6_match_spans_beets_parses_like_matches(
    backend: BeetsBackend,
) -> None:
    """The spans come from the same parser ``matches`` uses: a hit has spans."""
    query = r"'title::(?i)\b(christmas|jingle bells?)\b' , 'album::(?i)\bxmas\b'"
    item = _item("Jingle Bell Rock")
    assert backend.match_spans(query, item, "title") == [(0, 11)]
