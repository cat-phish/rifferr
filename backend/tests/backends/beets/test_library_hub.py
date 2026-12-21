"""BeetsBackend tests for F-LIBRARY-HUB (LIBRARY-HUB-1 .. -6)."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from rifferr.backends.beets import BeetsBackend, config
from rifferr.core.covers import ART_FIELD
from rifferr.core.selection import Selection
from rifferr.engine.manual import LibraryQuery, library_page
from tests.backends.beets.conftest import BeetsEnv, seed


def _readonly(env: BeetsEnv, extra: str = "") -> BeetsBackend:
    env.write_config(extra)
    config.load(env.beetsdir, lambda _sha: True)
    return BeetsBackend(env.beetsdir.resolve(), read_only=True)


def test_LIBRARY_HUB_1_readonly_missing_and_empty_db_returns_empty(beets_env: BeetsEnv) -> None:
    """Missing, zero-byte, and table-less DBs must not fail with readonly OperationalError."""
    ro = _readonly(beets_env)
    db = beets_env.beetsdir / "library.db"
    assert not db.exists()

    # Missing file
    assert ro.query(Selection()) == []
    assert ro.count(Selection()) == 0
    assert ro.browse(Selection()) == ([], 0, {})
    stats = ro.library_stats()
    assert stats.db_initialized is False
    assert stats.albums == 0
    assert ro.find_duplicates() == []
    assert ro.preview_path_drift().checked == 0
    assert ro.library_files([Path("/music/a.flac")]) == set()
    assert not db.exists()  # never created the file

    # Zero-byte file
    db.write_bytes(b"")
    assert ro.query(Selection()) == []
    assert ro.library_stats().db_initialized is False

    # Empty SQLite file with no beets tables
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE other (id INTEGER)")
    conn.commit()
    conn.close()
    assert ro.query(Selection()) == []
    assert ro.library_stats().db_initialized is False


def test_LIBRARY_HUB_2_browse_offset_lazy_items_and_no_art_hash(
    beets_env: BeetsEnv, tmp_path: Path
) -> None:
    backend = beets_env.backend()
    art = tmp_path / "cover.jpg"
    art.write_bytes(b"\xff\xd8\xff\xe0" + b"0" * 64)
    seed(
        backend,
        [
            {
                "albumartist": "Alpha",
                "album": "One",
                "year": 2001,
                "artpath": str(art).encode(),
                "items": [
                    {"title": "T1", "track": 1, "format": "FLAC"},
                    {"title": "T2", "track": 2, "format": "FLAC"},
                ],
            },
            {
                "albumartist": "Beta",
                "album": "Two",
                "year": 2002,
                "items": [{"title": "Only", "track": 1, "format": "MP3"}],
            },
            {
                "albumartist": "Gamma",
                "album": "Three",
                "year": 2003,
                "items": [{"title": "Last", "track": 1, "format": "FLAC"}],
            },
        ],
    )
    ro = BeetsBackend(beets_env.beetsdir.resolve(), read_only=True)

    # Lazy album browse: no items loaded, no art_sha256 hashed, item_counts still populated
    albums, total, counts = ro.browse(
        Selection(limit=2), offset=0, include_items=False, include_art_hash=False
    )
    assert total == 3
    assert [a.fields["album"] for a in albums] == ["One", "Two"]
    assert all(a.items == [] for a in albums)
    assert ART_FIELD not in albums[0].fields
    assert albums[0].fields.get("artpath") == str(art)
    assert counts[albums[0].id] == 2
    assert counts[albums[1].id] == 1

    # A failed review row looks up one album's folder without loading its tracks.
    located = library_page(
        ro, LibraryQuery(album=albums[0].id, include_items=False, include_art_hash=False)
    )
    assert len(located.albums) == 1
    assert located.albums[0].path == "/fake/One"
    assert located.albums[0].items == []
    assert albums[0].path is None

    # Offset pagination
    page2, total2, _ = ro.browse(
        Selection(limit=2), offset=2, include_items=False, include_art_hash=False
    )
    assert total2 == 3
    assert [a.fields["album"] for a in page2] == ["Three"]

    # Item scope returns only matching albums and their matching items
    item_albums, item_total, _ = ro.browse(Selection(query="title:Only", scope="item"))
    assert item_total == 1
    assert [a.fields["album"] for a in item_albums] == ["Two"]
    assert [i.fields["title"] for i in item_albums[0].items] == ["Only"]


def test_LIBRARY_HUB_3_album_art_info_without_items(beets_env: BeetsEnv, tmp_path: Path) -> None:
    backend = beets_env.backend()
    art = tmp_path / "cover.jpg"
    art.write_bytes(b"\xff\xd8\xff\xe0" + b"A" * 32)
    seed(
        backend,
        [
            {
                "albumartist": "Alpha",
                "album": "WithArt",
                "artpath": str(art).encode(),
                "items": [{"title": "T1", "track": 1}],
            },
            {
                "albumartist": "Beta",
                "album": "NoArt",
                "items": [{"title": "T1", "track": 1}],
            },
        ],
    )
    ro = BeetsBackend(beets_env.beetsdir.resolve(), read_only=True)
    all_albums = ro.query(Selection())
    by_name = {str(a.fields["album"]): a.id for a in all_albums}

    path, sha = ro.album_art_info(by_name["WithArt"])
    assert path == str(art)
    assert isinstance(sha, str)
    assert len(sha) == 64

    assert ro.album_art_info(by_name["NoArt"]) == (None, None)
    with pytest.raises(KeyError):
        ro.album_art_info("album-99999")


def test_LIBRARY_HUB_4_library_stats_sql_aggregates(beets_env: BeetsEnv, tmp_path: Path) -> None:
    backend = beets_env.backend()
    art = tmp_path / "c.jpg"
    art.write_bytes(b"\xff\xd8\xff\xe0abc")
    seed(
        backend,
        [
            {
                "albumartist": "Band A",
                "album": "First",
                "year": 2001,
                "genres": ["Rock"],
                "artpath": str(art).encode(),
                "items": [
                    {"title": "T1", "track": 1, "format": "FLAC", "length": 120.5},
                    {"title": "T2", "track": 2, "format": "FLAC", "length": 180.0},
                ],
            },
            {
                "albumartist": "Band B",
                "album": "Second",
                "year": 0,
                "genres": [],
                "items": [{"title": "T1", "track": 1, "format": "MP3", "length": 200.0}],
            },
        ],
    )
    ro = BeetsBackend(beets_env.beetsdir.resolve(), read_only=True)
    stats = ro.library_stats(recent_limit=10)
    assert stats.db_initialized is True
    assert stats.albums == 2
    assert stats.items == 3
    assert stats.artists == 2
    assert stats.total_length == pytest.approx(500.5)
    assert {f.format: (f.albums, f.items) for f in stats.formats} == {
        "FLAC": (1, 2),
        "MP3": (1, 1),
    }
    assert stats.attention.missing_art == 1
    assert stats.attention.missing_year == 1
    assert stats.attention.missing_genre == 1
    assert len(stats.recent) == 2
    assert "rifferr" in stats.plugins


def test_LIBRARY_HUB_5_find_duplicates_by_album_mbid_and_item(beets_env: BeetsEnv) -> None:
    backend = beets_env.backend()
    seed(
        backend,
        [
            {
                "albumartist": "Band",
                "album": "Same",
                "year": 2000,
                "mb_albumid": "mb-1",
                "items": [{"title": "Track", "artist": "Band", "track": 1, "format": "FLAC"}],
            },
            {
                "albumartist": "Band",
                "album": "Same",
                "year": 2000,
                "mb_albumid": "mb-1",
                "items": [{"title": "Track", "artist": "Band", "track": 1, "format": "MP3"}],
            },
            {
                "albumartist": "Unique",
                "album": "Solo",
                "year": 2005,
                "items": [{"title": "Other", "artist": "Unique", "track": 1, "format": "FLAC"}],
            },
        ],
    )
    ro = BeetsBackend(beets_env.beetsdir.resolve(), read_only=True)
    by_album = ro.find_duplicates(by="album")
    assert len(by_album) == 1
    assert len(by_album[0].entries) == 2

    by_mbid = ro.find_duplicates(by="mb_albumid")
    assert len(by_mbid) == 1
    assert by_mbid[0].key == "mb-1"

    by_item = ro.find_duplicates(by="item")
    assert len(by_item) == 1
    assert len(by_item[0].entries) == 2


def test_LIBRARY_EDITIONS_7_find_duplicates_loose(beets_env: BeetsEnv) -> None:
    from rifferr.core.editions import LooseMatch

    backend = beets_env.backend()

    def album(artist: str, title: str, rg: str = "") -> dict[str, object]:
        return {
            "albumartist": artist,
            "album": title,
            "mb_releasegroupid": rg,
            "items": [{"title": "t", "artist": artist, "track": 1, "format": "FLAC"}],
        }

    seed(
        backend,
        [
            album("GBH", "City Baby's Revenge"),
            album("GBH", "City Babys Revenge"),
            album("GBH", "Midnight Madness", "rg-1"),
            album("GBH", "Midnight Madness and Beyond", "rg-1"),
            album("Subhumans", "Time Flies + Rats"),
            album("The Subhumans", "Time Flies + Rats"),
            album("GBH", "Perfume and Piss (EP)"),
            album("GBH", "Perfume and Piss"),
        ],
    )
    ro = BeetsBackend(beets_env.beetsdir.resolve(), read_only=True)
    loose = LooseMatch(ignore=[r"\s*[(\[]ep[)\]]\s*$"])
    groups = ro.find_duplicates(by="loose", loose=loose)
    titles = sorted(sorted(e.label for e in g.entries) for g in groups)
    assert titles == [
        ["GBH - City Baby's Revenge", "GBH - City Babys Revenge"],
        ["GBH - Midnight Madness", "GBH - Midnight Madness and Beyond"],
        ["GBH - Perfume and Piss", "GBH - Perfume and Piss (EP)"],
    ]
    assert len({g.key for g in groups}) == 3
    assert len(ro.find_duplicates(by="loose", query="albumartist:Subhumans")) == 0


def test_LIBRARY_HUB_6_preview_path_drift(beets_env: BeetsEnv) -> None:
    backend = beets_env.backend()
    seed(
        backend,
        [
            {
                "albumartist": "Band",
                "album": "Misplaced",
                "items": [{"title": "One", "track": 1}],
            }
        ],
    )
    ro = BeetsBackend(beets_env.beetsdir.resolve(), read_only=True)
    drift = ro.preview_path_drift()
    assert drift.checked == 1
    assert drift.drifted == 1
    assert drift.albums[0].label == "Band - Misplaced"
    assert drift.albums[0].current_dir == "/fake/Misplaced"
    assert "Band" in drift.albums[0].expected_dir


# -- LIBRARY-HUB-13: the letter bar's query terms, exactly as the frontend builds them ----
# (frontend/src/letterBar.ts, skip_words ["The"]); pins beets' regex query, shlex split and AND.
_B = "'albumartist::(?i)^(?:(?:The) |(?!(?:The) ))[b]'"
_A_TO_F = (
    "'albumartist::(?i)^(?:(?:The) |(?!(?:The) ))[aæàáâãäåāăąǎǟǡǻȁȃȧbcçćĉċčdđðďeèéêëēĕėęěȅȇȩf]'"
)
_O = "'albumartist::(?i)^(?:(?:The) |(?!(?:The) ))[oøœòóôõöōŏőơǒǫǭȍȏȫȭȯȱ]'"
_OTHER = "'albumartist::(?i)^(?:(?:The) |(?!(?:The) ))[^aæàáâãäåāăąǎǟǡǻȁȃȧbcçćĉċčdđðďeèéêëēĕėęěȅȇȩfgĝğġģǧǵhħĥȟiıìíîïĩīĭįİǐȉȋjĵǰkĸķǩlłĺļľmnŋñńņňǹoøœòóôõöōŏőơǒǫǭȍȏȫȭȯȱpqrŕŗřȑȓsßśŝşšſștþŧţťțuùúûüũūŭůűųưǔǖǘǚǜȕȗvwŵxyýÿŷȳzźżž]'"  # noqa: E501, RUF001


def test_LIBRARY_HUB_13_letter_terms_in_beets(beets_env: BeetsEnv) -> None:
    backend = beets_env.backend()
    names = [
        "The Beatles",
        "Theatre of Tragedy",
        "bad manners",
        "Ólafur Arnalds",
        "Øystein",
        "Faith No More",
        "10cc",
    ]
    seed(
        backend,
        [
            {"albumartist": n, "album": f"A{i}", "year": 2000 + i, "items": [{"title": "t"}]}
            for i, n in enumerate(names)
        ],
    )

    def artists(query: str, scope: str = "album") -> set[str]:
        sel = Selection(query=query, scope=scope)  # type: ignore[arg-type]
        snaps, _, _ = backend.browse(sel, include_items=scope == "item", include_art_hash=False)
        return {str(s.fields["albumartist"]) for s in snaps}

    assert artists(_B) == {"The Beatles", "bad manners"}
    assert artists(_O) == {"Ólafur Arnalds", "Øystein"}
    assert artists(_A_TO_F) == {"The Beatles", "bad manners", "Faith No More"}
    assert artists(_OTHER) == {"10cc"}
    assert artists(f"year:2000..2002 {_B}") == {"The Beatles", "bad manners"}
    assert artists(f"year:2002 {_B}") == {"bad manners"}
    assert artists(_B, "item") == {"The Beatles", "bad manners"}


def test_FIELD_SUGGEST_2_3_beets_values_by_scope_without_art(
    beets_env: BeetsEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    from rifferr.core.library import ValueQuery

    ro = _readonly(beets_env)
    genres = ValueQuery(field="genres", scope="album")
    assert ro.field_values(genres) == []
    assert not (beets_env.beetsdir / "library.db").exists()
    backend = beets_env.backend()
    seed(
        backend,
        [
            {
                "albumartist": "Band",
                "album": title,
                "genres": values,
                "mood": "Straße",
                "items": [{"title": "one"}, {"title": "two"}],
            }
            for title, values in [
                ("Zulu", ["Punk", "ska"]),
                ("Alpha", ["ska", "Jazz"]),
                ("Beta", []),
            ]
        ],
    )
    with backend.library() as lib:
        item = next(iter(lib.items()))
        item.genres = ["Track genre"]
        item.store()
    monkeypatch.setattr(
        "rifferr.backends.beets.snapshots.art_file", lambda _: pytest.fail("read art")
    )
    assert ro.field_values(genres) == ["ska", "Jazz", "Punk"]
    assert ro.field_values(ValueQuery(field="genres", scope="item", q="ack")) == ["Track genre"]
    assert ro.field_values(ValueQuery(field="mood", scope="album", q="STRASS")) == ["Straße"]
    assert ro.field_values(ValueQuery(field="album", scope="album", q="%")) == []
    assert ro.field_values(ValueQuery(field="album", scope="album", q="u", limit=1)) == ["Zulu"]
    assert ro.field_values(ValueQuery(field="year", scope="album")) is None
    assert ro.field_values(ValueQuery(field="added", scope="item")) is None
