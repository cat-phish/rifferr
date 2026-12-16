"""F-REVIEW-AUDIO REVIEW-AUDIO-6: ``items.audio`` against a real (temp) beets library."""

from __future__ import annotations

from pathlib import Path

import pytest

from rifferr.backends.beets import BeetsBackend
from rifferr.core.selection import Selection
from rifferr.worker.readonly import RequestFailed, item_audio
from tests.backends.beets.conftest import BeetsEnv, seed


def test_REVIEW_AUDIO_6_beets_items_audio_finds_the_stored_path(
    beets_env: BeetsEnv, tmp_path: Path
) -> None:
    backend = beets_env.backend()
    seed(backend, [{"albumartist": "GBH", "album": "City", "items": [{"title": "T", "track": 1}]}])
    song = tmp_path / "01 T.flac"
    song.write_bytes(b"x" * 10)
    with backend.library() as lib:  # seed paths are fake; point the item at a real file
        stored = next(iter(lib.items()))
        stored.path = str(song).encode()
        stored.store()
    ro = BeetsBackend(beets_env.beetsdir.resolve(), read_only=True)
    (album,) = ro.query(Selection())
    item = album.items[0]
    answer = item_audio(ro, {"payload": {"item_id": item.id}})
    assert (answer["path"], answer["size"]) == (str(song), 10)
    for unknown in ("item-99999", "album-1", "junk"):
        with pytest.raises(RequestFailed) as exc:
            item_audio(ro, {"payload": {"item_id": unknown}})
        assert exc.value.code == "not_found"
