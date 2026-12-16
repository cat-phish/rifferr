"""F-REVIEW-AUDIO REVIEW-AUDIO-6, -7: ``GET /api/items/{item_id}/audio``."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from rifferr.api.routes import audio
from rifferr.worker.previews import PreviewFailed, PreviewUnavailable
from tests.api.conftest import Api

DATA = bytes(range(256)) * 4  # 1024 bytes


@pytest.fixture
def song(tmp_path: Path) -> Path:
    path = tmp_path / "music" / "01 Sick Boy.flac"
    path.parent.mkdir()
    path.write_bytes(DATA)
    return path


def _worker(api: Api, monkeypatch: pytest.MonkeyPatch, answer: Any) -> list[dict[str, Any]]:
    """Answer the read-only worker's ``items.audio`` with ``answer`` (or raise it)."""
    asked: list[dict[str, Any]] = []

    async def request(profile: str, req: dict[str, Any], **_: Any) -> dict[str, Any]:
        asked.append(req)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(api.state.previews, "request", request)
    return asked


def _url(item_id: str = "item-1") -> str:
    return f"/api/items/{item_id}/audio"


def _no_path(r: Any, song: Path) -> None:
    text = r.text + " ".join(f"{k}: {v}" for k, v in r.headers.items())
    assert str(song.parent) not in text  # REVIEW-AUDIO-7


async def test_REVIEW_AUDIO_6_streams_the_file_with_its_media_type(
    api: Api, monkeypatch: pytest.MonkeyPatch, song: Path
) -> None:
    asked = _worker(api, monkeypatch, {"path": str(song), "size": 1024, "mtime": 1.0})
    r = await api.client.get(_url(), params={"profile": "main"})
    assert r.status_code == 200
    assert r.content == DATA
    assert r.headers["content-type"] == "audio/flac"
    assert r.headers["accept-ranges"] == "bytes"
    assert r.headers["cache-control"] == "private, no-store"  # REVIEW-AUDIO-7
    assert asked == [{"kind": "items.audio", "payload": {"item_id": "item-1"}}]
    _no_path(r, song)


async def test_REVIEW_AUDIO_6_range_gives_206_and_out_of_range_416(
    api: Api, monkeypatch: pytest.MonkeyPatch, song: Path
) -> None:
    _worker(api, monkeypatch, {"path": str(song), "size": 1024, "mtime": 1.0})
    params = {"profile": "main"}
    r = await api.client.get(_url(), params=params, headers={"Range": "bytes=100-199"})
    assert r.status_code == 206
    assert r.headers["content-range"] == "bytes 100-199/1024"
    assert r.content == DATA[100:200]
    assert r.headers["cache-control"] == "private, no-store"
    r = await api.client.get(_url(), params=params, headers={"Range": "bytes=5000-"})
    assert r.status_code == 416
    assert r.headers["content-range"] == "bytes */1024"
    _no_path(r, song)


@pytest.mark.parametrize(
    ("name", "media"),
    [
        ("a.MP3", "audio/mpeg"),
        ("a.m4a", "audio/mp4"),
        ("a.ogg", "audio/ogg"),
        ("a.wav", "audio/wav"),
        ("a.xyz", "application/octet-stream"),
    ],
)
def test_REVIEW_AUDIO_6_media_type_from_the_extension(name: str, media: str) -> None:
    assert audio.media_type(f"/m/{name}") == media


async def test_REVIEW_AUDIO_6_unknown_item_and_missing_file_are_404(
    api: Api, monkeypatch: pytest.MonkeyPatch, song: Path
) -> None:
    _worker(api, monkeypatch, PreviewFailed("not_found", "audio of item item-9 not found"))
    r = await api.client.get(_url("item-9"), params={"profile": "main"})
    assert (r.status_code, r.json()["error"]["code"]) == (404, "not_found")
    gone = song.parent / "gone.flac"
    _worker(api, monkeypatch, {"path": str(gone), "size": 1, "mtime": 1.0})
    r = await api.client.get(_url(), params={"profile": "main"})
    assert (r.status_code, r.json()["error"]["code"]) == (404, "not_found")
    _no_path(r, song)
    _worker(api, monkeypatch, {"path": str(song.parent), "size": 1, "mtime": 1.0})
    r = await api.client.get(_url(), params={"profile": "main"})
    assert r.status_code == 404
    _no_path(r, song)


async def test_REVIEW_AUDIO_6_worker_down_is_503(api: Api, monkeypatch: pytest.MonkeyPatch) -> None:
    _worker(api, monkeypatch, PreviewUnavailable("read-only worker unavailable"))
    r = await api.client.get(_url(), params={"profile": "main"})
    assert (r.status_code, r.json()["error"]["code"]) == (503, "preview_unavailable")


async def test_REVIEW_AUDIO_6_real_read_only_worker_answers_404(api: Api) -> None:
    r = await api.client.get(_url("item-nope"), params={"profile": "main"})
    assert (r.status_code, r.json()["error"]["code"]) == (404, "not_found")


async def test_REVIEW_AUDIO_7_no_store_and_no_path_in_headers_or_errors(
    api: Api, monkeypatch: pytest.MonkeyPatch, song: Path
) -> None:
    _worker(api, monkeypatch, {"path": str(song), "size": 1024, "mtime": 1.0})
    ok = await api.client.get(_url(), params={"profile": "main"}, headers={"Range": "bytes=0-9"})
    assert ok.headers["cache-control"] == "private, no-store"
    assert "content-disposition" not in ok.headers
    _no_path(ok, song)
    song.unlink()
    gone = await api.client.get(_url(), params={"profile": "main"})
    assert gone.status_code == 404
    _no_path(gone, song)
