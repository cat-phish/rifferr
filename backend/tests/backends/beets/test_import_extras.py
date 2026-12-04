"""F-IMPORT-EXTRAS against a real beets library: files a matched release doesn't list.

Contract tests (IMPORT-EXTRAS-1) for what beets does with ``AlbumMatch.extra_items``: they
join the album and inherit its album-level fields. Candidates come from the fixture
metadata source, so nothing talks to MusicBrainz.
"""

from __future__ import annotations

from pathlib import Path

from rifferr.backends.beets import BeetsBackend, config
from rifferr.core.imports import extras_numbering
from rifferr.core.selection import Selection
from tests.backends.beets.conftest import BeetsEnv
from tests.backends.beets.test_decisions import RUN, backend

# The fixture folder has "01 First.flac" and "02 Second.flac"; this release lists only
# "First", so "Second" is an extra file.
ONE_TRACK = {
    "album_id": "short",
    "album": "Short Release",
    "artist": "Fixture Artist",
    "year": 2001,
    "label": "Captain Fixture",
    "country": "GB",
    "media": "CD",
    "search": False,
    "tracks": [{"title": "First", "length": 0.5}],
}
OTHER = {
    "album_id": "other",
    "album": "Something Else",
    "artist": "Nobody",
    "tracks": [{"title": "Zzz", "length": 300.0}, {"title": "Yyy", "length": 300.0}],
}


def _decided(env: BeetsEnv):  # type: ignore[no-untyped-def]
    b = backend(env, [OTHER, ONE_TRACK])
    env.inbox_album()
    (q,) = b.import_folder(env.inbox, "auto", None, run_id=RUN).questions
    found = b.lookup(Path(q.path), ids=["short"])
    result = b.import_decided(
        Path(q.path),
        "candidate",
        fingerprint=q.fingerprint,
        candidate_id="RifferrFixture:short",
        run_id=RUN,
    )
    return b, found, result


def test_IMPORT_EXTRAS_1_extra_files_join_the_album_with_its_fields(beets_env: BeetsEnv) -> None:
    b, _, result = _decided(beets_env)
    (album,) = result.imported
    assert len(album.items) == 2
    for item in album.items:  # beets passes the release's album fields to every track
        f = item.fields
        assert (f["album"], f["year"], f["label"], f["country"]) == (
            "Short Release",
            2001,
            "Captain Fixture",
            "GB",
        )
        assert f["mb_albumid"] == "short"
    extra = next(i for i in album.items if i.fields["title"] == "Second")
    assert result.extras == {album.id: [extra.id]}
    assert b.query(Selection(run_id=RUN))[0].id == album.id


def test_IMPORT_EXTRAS_2_numbering_follows_the_last_matched_track(beets_env: BeetsEnv) -> None:
    _, _, result = _decided(beets_env)
    (album,) = result.imported
    changes = {
        t.target.id: {c.field: c.new for c in t.changes}
        for t in extras_numbering(album, result.extras[album.id])
    }
    extra = next(i for i in album.items if i.fields["title"] == "Second")
    first = next(i for i in album.items if i.fields["title"] == "First")
    assert changes[extra.id] == {"track": 2, "tracktotal": 2, "disc": 1, "not_on_release": "1"}
    assert changes[first.id] == {"tracktotal": 2}


def test_IMPORT_EXTRAS_5_candidate_shows_where_extras_go(beets_env: BeetsEnv) -> None:
    _, found, _ = _decided(beets_env)
    short = next(c for c in found.candidates if c.id == "RifferrFixture:short")
    (extra,) = short.extras_as
    assert Path(extra.item).name == "02 Second.flac"
    assert (extra.disc, extra.track) == (1, 2)


def test_IMPORT_EXTRAS_1a_importing_the_folder_again_replaces_the_extras(
    beets_env: BeetsEnv,
) -> None:
    backend(beets_env, [OTHER, ONE_TRACK])
    cfg = beets_env.beetsdir / "config.yaml"  # in place, so the second import sees the same paths
    cfg.write_text(cfg.read_text().replace("copy: yes", "copy: no"))
    config.reset()  # loaded once per process; load the in-place config instead
    config.load(beets_env.beetsdir, lambda _sha: True)
    b = BeetsBackend(beets_env.beetsdir.resolve())
    beets_env.inbox_album()
    for _ in range(2):
        (q,) = b.import_folder(beets_env.inbox, "auto", None, run_id=RUN).questions
        b.lookup(Path(q.path), ids=["short"])
        result = b.import_decided(
            Path(q.path),
            "candidate",
            fingerprint=q.fingerprint,
            candidate_id="RifferrFixture:short",
            run_id=RUN,
            options={"duplicate_action": "keep"},  # the same files: keep, then beets replaces
        )
    (album,) = result.imported
    (only,) = b.query(Selection())  # the old album went with its last item
    assert only.id == album.id
    paths = [i.path for i in only.items]
    assert len(paths) == len(set(paths)) == 2  # one item per file
