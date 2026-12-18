"""F-REVIEW-CONTEXT on beets: ``explain_query`` splits a query as beets does and tests
each term on the album (REVIEW-CONTEXT-2, -3). Contract tests: they pin beets' query
parsing (AND words, ``,`` OR, ``^`` NOT, ranges, missing fields)."""

from __future__ import annotations

from rifferr.backends.beets import BeetsBackend
from rifferr.core.selection import Selection
from rifferr.core.snapshot import AlbumSnapshot
from rifferr.steps.choose_scope import matched_shown
from rifferr.steps.tags_choose import with_facts
from tests.backends.beets.conftest import BeetsEnv, seed


def _album(env: BeetsEnv) -> tuple[AlbumSnapshot, BeetsBackend]:
    backend = env.backend()
    seed(
        backend,
        [
            {
                "albumartist": "Zounds",
                "album": "Can't Cheat Karma",
                "albumtype": '7", 45 RPM',
                "items": [{"title": t, "length": 150.0} for t in ("A", "B", "C")],
            }
        ],
    )
    (album,) = backend.query(Selection())
    return album, backend


def test_REVIEW_CONTEXT_2_and_terms_with_ranges_and_not(beets_env: BeetsEnv) -> None:
    album, backend = _album(beets_env)
    query = "rf_items:..3 rf_length:..1199 ^albumtype:ep albumkind::^x$"
    album = with_facts(backend, album, query)
    terms = backend.explain_query(query, album)
    got = [(t.term, t.fields, t.values, t.matched) for t in terms]
    assert got == [
        ("rf_items:..3", ["rf_items"], {"rf_items": 3}, True),
        ("rf_length:..1199", ["rf_length"], {"rf_length": 450}, True),
        ("^albumtype:ep", ["albumtype"], {"albumtype": '7", 45 RPM'}, True),
        ("albumkind::^x$", ["albumkind"], {"albumkind": None}, False),  # missing field
    ]


def test_REVIEW_CONTEXT_3_an_or_is_one_term(beets_env: BeetsEnv) -> None:
    album, backend = _album(beets_env)
    query = "albumtype:single , albumtype:45"
    (term,) = backend.explain_query(query, album)
    assert (term.term, term.fields, term.matched) == (query, ["albumtype"], True)


def test_REVIEW_POLISH_6_on_beets_only_the_or_alternative_that_matched(
    beets_env: BeetsEnv,
) -> None:
    album, backend = _album(beets_env)
    query = "albumtype:single , rf_items:3.. , ^album:Karma"
    album = with_facts(backend, album, query)
    show = ["album", "albumtype", "rf_items"]
    assert matched_shown(backend, query, album, show) == ["rf_items"]


def test_REVIEW_POLISH_6_on_beets_a_failed_and_branch_marks_nothing(beets_env: BeetsEnv) -> None:
    album, backend = _album(beets_env)
    query = "albumtype:45 album:Nope , rf_items:3.."
    album = with_facts(backend, album, query)
    show = ["album", "albumtype", "rf_items"]
    assert matched_shown(backend, query, album, show) == ["rf_items"]
