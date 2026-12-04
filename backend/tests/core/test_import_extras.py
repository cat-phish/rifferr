"""F-IMPORT-EXTRAS numbering, pure (IMPORT-EXTRAS-2, -3)."""

from __future__ import annotations

from typing import Any

from rifferr.core.imports import extras_numbering, extras_start
from rifferr.core.snapshot import AlbumSnapshot, ItemSnapshot


def album(*items: dict[str, Any]) -> AlbumSnapshot:
    return AlbumSnapshot(
        id="a",
        path=None,
        fields={},
        items=[ItemSnapshot(id=str(n), path=f"/{n}", fields=f) for n, f in enumerate(items)],
    )


def changes(a: AlbumSnapshot, extras: list[str]) -> dict[str, dict[str, Any]]:
    return {t.target.id: {c.field: c.new for c in t.changes} for t in extras_numbering(a, extras)}


def test_IMPORT_EXTRAS_2_extras_go_after_the_last_track_of_the_last_disc() -> None:
    a = album(
        {"disc": 1, "track": 1},
        {"disc": 2, "track": 1},
        {"disc": 2, "track": 2},
        {"disc": 1, "track": 5},  # an extra numbered like a matched track: no collision
        {"disc": 0, "track": 0},
    )
    got = changes(a, ["3", "4"])
    assert got["3"] == {"track": 3, "tracktotal": 4, "disc": 2, "not_on_release": "1"}
    assert got["4"] == {"track": 4, "tracktotal": 4, "disc": 2, "not_on_release": "1"}
    assert got["1"] == got["2"] == {"tracktotal": 4}  # the last disc counts its files
    assert "0" not in got  # other discs keep their totals


def test_IMPORT_EXTRAS_2_no_disc_numbers_and_nothing_to_do() -> None:
    a = album({"track": 1}, {"track": 2}, {"title": "bonus"})
    assert changes(a, ["2"])["2"] == {"track": 3, "tracktotal": 3, "not_on_release": "1"}
    assert changes(a, []) == {}
    assert changes(album({"track": 1}), ["0"]) == {}  # no matched track to follow
    assert extras_start([]) == (0, 0)
