"""C-BACKEND amendment (F-CHOICE-SCOPE CHOICE-SCOPE-6): ``FakeBackend.match_spans`` follows
the beets rules for the fake's query subset (AND of field terms, ``^`` NOT)."""

from __future__ import annotations

import pytest

from rifferr.backends.base import match_spans
from rifferr.backends.fake import FakeBackend
from rifferr.core.snapshot import ItemSnapshot


def _item(title: str) -> ItemSnapshot:
    return ItemSnapshot(id="1", path="/x.flac", fields={"title": title, "track": 7})


@pytest.mark.parametrize(
    ("query", "title", "spans"),
    [
        (r"'title::(?i)\bchristmas\b'", "Christmas in Prison", [(0, 9)]),
        ("title::Sleigh", "sleigh ride", []),
        ("title:PRISON", "Christmas in Prison", [(13, 19)]),
        ("title:christ title::mas", "Christmas", [(0, 9)]),
        ("title:christmas ^title:prison", "Christmas", [(0, 9)]),
        ("^title:christmas", "Christmas", []),
        ("album:christmas", "Christmas", []),
        ("track:7", "7", []),
        ("title::^", "Christmas", []),
    ],
)
def test_BACKEND_15_CHOICE_SCOPE_6_match_spans_fake(
    query: str, title: str, spans: list[tuple[int, int]]
) -> None:
    assert FakeBackend().match_spans(query, _item(title), "title") == spans


def test_BACKEND_15_match_spans_default_is_empty() -> None:
    """A backend without ``match_spans`` highlights nothing."""

    class Plain:
        pass

    assert match_spans(Plain(), "title:x", _item("x"), "title") == []
