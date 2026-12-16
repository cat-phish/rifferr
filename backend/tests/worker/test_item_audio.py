"""F-REVIEW-AUDIO REVIEW-AUDIO-6: the read-only worker's ``items.audio`` request."""

from __future__ import annotations

from pathlib import Path

import pytest

from rifferr.backends.fake import FakeBackend
from rifferr.worker.readonly import RequestFailed, item_audio


def _request(item_id: str) -> dict[str, object]:
    return {"kind": "items.audio", "payload": {"item_id": item_id}}


def test_REVIEW_AUDIO_6_items_audio_answers_path_size_and_mtime(tmp_path: Path) -> None:
    song = tmp_path / "01 Sick Boy.flac"
    song.write_bytes(b"fLaC" + b"\0" * 96)
    fb = FakeBackend()
    album = fb.add_album({"album": "A", "items": [{"title": "Sick Boy", "path": str(song)}]})
    answer = item_audio(fb, _request(album.items[0].id))  # type: ignore[arg-type]
    assert answer["path"] == str(song)
    assert answer["size"] == 100
    assert answer["mtime"] == song.stat().st_mtime


@pytest.mark.parametrize("case", ["unknown", "gone", "folder"])
def test_REVIEW_AUDIO_6_items_audio_not_found_without_the_path(tmp_path: Path, case: str) -> None:
    fb = FakeBackend()
    path = tmp_path / "gone.flac" if case != "folder" else tmp_path
    album = fb.add_album({"album": "A", "items": [{"title": "T", "path": str(path)}]})
    item_id = "item-nope" if case == "unknown" else album.items[0].id
    with pytest.raises(RequestFailed) as exc:
        item_audio(fb, _request(item_id))  # type: ignore[arg-type]
    assert exc.value.code == "not_found"
    assert str(tmp_path) not in str(exc.value)  # REVIEW-AUDIO-7


def test_REVIEW_AUDIO_6_items_audio_needs_an_item_id() -> None:
    with pytest.raises(RequestFailed) as exc:
        item_audio(FakeBackend(), {"kind": "items.audio", "payload": {}})
    assert exc.value.code == "bad_request"
