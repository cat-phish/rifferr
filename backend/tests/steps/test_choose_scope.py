"""Shown fields a suggestion matched on a choice card (F-REVIEW-POLISH REVIEW-POLISH-6)."""

from __future__ import annotations

from rifferr.backends.fake import FakeBackend
from rifferr.core.snapshot import AlbumSnapshot
from rifferr.steps.choose_scope import matched_shown

SHOW = ["media", "label", "country", "album"]


def album(**fields: object) -> tuple[FakeBackend, AlbumSnapshot]:
    backend = FakeBackend()
    return backend, backend.add_album({"album": "A", **fields})


def test_REVIEW_POLISH_6_positive_matching_terms_on_shown_fields() -> None:
    backend, a = album(media="Vinyl", label="Sub Pop", country="US")
    got = matched_shown(backend, "media:Vinyl label:Sub country:US", a, ["country", "media"])
    assert got == ["country", "media"]  # in show order


def test_REVIEW_POLISH_6_or_alternatives_count_one_by_one() -> None:
    backend, a = album(media="CD", label="Sub Pop")
    got = matched_shown(backend, "media:Vinyl , label:Sub", a, SHOW)
    assert got == ["label"]


def test_REVIEW_POLISH_6_negated_terms_are_left_out() -> None:
    backend, a = album(media="Vinyl", label="Sub Pop", album="A")
    got = matched_shown(backend, "^album::[(]Vinyl[)]$ ^label:Matador media:Vinyl", a, SHOW)
    assert got == ["media"]


def test_REVIEW_POLISH_6_an_and_branch_that_failed_marks_nothing() -> None:
    backend, a = album(media="Vinyl", label="Sub Pop", country="US")
    assert matched_shown(backend, "media:Vinyl label:Matador", a, SHOW) == []
    got = matched_shown(backend, "media:Vinyl label:Matador , country:US", a, SHOW)
    assert got == ["country"]


def test_REVIEW_POLISH_6_fields_not_shown_are_left_out() -> None:
    backend, a = album(media="Vinyl", label="Sub Pop")
    assert matched_shown(backend, "media:Vinyl label:Sub", a, ["label"]) == ["label"]


def test_REVIEW_POLISH_6_a_query_that_does_not_parse_gives_nothing() -> None:
    backend, a = album(media="Vinyl")
    assert matched_shown(backend, "media:'Vinyl", a, SHOW) == []
    assert matched_shown(backend, "not a term", a, SHOW) == []
