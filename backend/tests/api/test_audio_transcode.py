"""F-REVIEW-AUDIO REVIEW-AUDIO-9 to -11: MP3 transcoding with a fake ``ffmpeg`` on PATH.
No real decoding: the fake writes its arguments to a file and prints a few bytes."""

from __future__ import annotations

import asyncio
import os
import signal
from pathlib import Path
from typing import Any

import pytest
from starlette.requests import ClientDisconnect
from starlette.types import Message

from rifferr.api import transcode
from rifferr.api.transcode import TooManyTranscodes, TranscodeResponse, Transcodes
from tests.api.conftest import Api

FAKE = """#!/bin/sh
printf '%s\\n' "$@" > "$FAKE_FFMPEG_ARGS"
if [ "$FAKE_FFMPEG_MODE" = hang ]; then
  trap '' TERM
  printf 'ID3'
  while :; do sleep 0.05; printf 'x'; done
fi
printf 'MP3BYTES'
"""


@pytest.fixture
def ffmpeg(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A fake ffmpeg first on PATH; returns the file it writes its arguments to."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake = bin_dir / "ffmpeg"
    fake.write_text(FAKE)
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    args = tmp_path / "args.txt"
    monkeypatch.setenv("FAKE_FFMPEG_ARGS", str(args))
    return args


@pytest.fixture
def song(tmp_path: Path) -> Path:
    path = tmp_path / "music" / "01 Track.wma"
    path.parent.mkdir()
    path.write_bytes(b"x" * 64)
    return path


def _worker(api: Api, monkeypatch: pytest.MonkeyPatch, song: Path, length: float = 200.0) -> None:
    async def request(profile: str, req: dict[str, Any], **_: Any) -> dict[str, Any]:
        return {"path": str(song), "size": 64, "mtime": 1.0, "length": length}

    monkeypatch.setattr(api.state.previews, "request", request)


URL = "/api/items/item-1/audio"


def _argv(song: Path, seek: list[str]) -> list[str]:
    return [
        "-nostdin", "-hide_banner", "-loglevel", "error", *seek, "-i", str(song),
        "-map", "0:a:0", "-vn", "-c:a", "libmp3lame", "-b:a", "192k", "-f", "mp3", "pipe:1",
    ]  # fmt: skip


async def test_REVIEW_AUDIO_9_fixed_argv_streams_mp3_without_range(
    api: Api, monkeypatch: pytest.MonkeyPatch, ffmpeg: Path, song: Path
) -> None:
    _worker(api, monkeypatch, song)
    r = await api.client.get(URL, params={"profile": "main", "transcode": "1"})
    assert r.status_code == 200
    assert r.content == b"MP3BYTES"
    assert r.headers["content-type"] == "audio/mpeg"
    assert r.headers["cache-control"] == "private, no-store"
    assert "accept-ranges" not in r.headers
    assert ffmpeg.read_text().splitlines() == _argv(song, [])
    assert api.state.transcodes.running == {}  # the slot is free after the response


async def test_REVIEW_AUDIO_9_start_adds_ss_before_the_input(
    api: Api, monkeypatch: pytest.MonkeyPatch, ffmpeg: Path, song: Path
) -> None:
    _worker(api, monkeypatch, song)
    r = await api.client.get(URL, params={"profile": "main", "transcode": "1", "start": "120"})
    assert r.status_code == 200
    assert ffmpeg.read_text().splitlines() == _argv(song, ["-ss", "120.000"])


@pytest.mark.parametrize(
    ("params", "status"),
    [
        ({"transcode": "1", "start": "abc"}, 400),
        ({"transcode": "1", "start": "-1"}, 400),
        ({"transcode": "1", "start": "nan"}, 400),
        ({"transcode": "1", "start": "201"}, 400),  # past the track's 200 s
        ({"start": "10"}, 400),  # start only with transcode
    ],
)
async def test_REVIEW_AUDIO_9_bad_start_is_rejected_before_ffmpeg(
    api: Api,
    monkeypatch: pytest.MonkeyPatch,
    ffmpeg: Path,
    song: Path,
    params: dict[str, str],
    status: int,
) -> None:
    _worker(api, monkeypatch, song)
    r = await api.client.get(URL, params={"profile": "main", **params})
    assert r.status_code == status
    assert not ffmpeg.exists()


async def test_REVIEW_AUDIO_10_third_transcode_per_profile_is_429(
    api: Api, monkeypatch: pytest.MonkeyPatch, ffmpeg: Path, song: Path
) -> None:
    _worker(api, monkeypatch, song)
    api.state.transcodes.running["main"] = 2
    r = await api.client.get(URL, params={"profile": "main", "transcode": "1"})
    assert (r.status_code, r.json()["error"]["code"]) == (429, "too_many_transcodes")
    assert r.headers["retry-after"] == "2"
    assert not ffmpeg.exists()


async def test_REVIEW_AUDIO_10_cap_counts_per_profile(
    ffmpeg: Path, song: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_FFMPEG_MODE", "hang")
    monkeypatch.setattr(transcode, "KILL_GRACE", 0.1)
    pool = Transcodes()
    first = await pool.start("main", str(song), None)
    second = await pool.start("main", str(song), None)
    with pytest.raises(TooManyTranscodes):
        await pool.start("main", str(song), None)
    other = await pool.start("listen", str(song), None)
    for running in (first, second, other):
        await running.close()
    assert pool.running == {}


async def test_REVIEW_AUDIO_10_sigterm_then_sigkill_after_the_grace(
    ffmpeg: Path, song: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_FFMPEG_MODE", "hang")  # the fake ignores SIGTERM
    monkeypatch.setattr(transcode, "KILL_GRACE", 0.3)
    sent: list[int] = []
    pool = Transcodes()
    running = await pool.start("main", str(song), None)
    proc = running.proc
    assert proc.stdout is not None
    assert await proc.stdout.read(3) == b"ID3"  # the fake has set its trap by now
    real_terminate, real_kill = proc.terminate, proc.kill
    monkeypatch.setattr(proc, "terminate", lambda: (sent.append(signal.SIGTERM), real_terminate()))
    monkeypatch.setattr(proc, "kill", lambda: (sent.append(signal.SIGKILL), real_kill()))
    loop = asyncio.get_running_loop()
    began = loop.time()
    await running.close()
    assert sent == [signal.SIGTERM, signal.SIGKILL]
    assert loop.time() - began >= 0.3
    assert proc.returncode == -signal.SIGKILL
    assert pool.running == {}


async def test_REVIEW_AUDIO_10_client_disconnect_stops_ffmpeg(
    ffmpeg: Path, song: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_FFMPEG_MODE", "hang")
    monkeypatch.setattr(transcode, "KILL_GRACE", 0.1)
    pool = Transcodes()
    running = await pool.start("main", str(song), None)
    response = TranscodeResponse(running, headers={})
    bodies: list[bytes] = []

    async def send(message: Message) -> None:
        if message["type"] == "http.response.body":
            if bodies:
                raise OSError("client went away")
            bodies.append(message["body"])

    async def receive() -> Message:
        await asyncio.Event().wait()
        return {}

    scope: dict[str, Any] = {"type": "http", "method": "GET", "asgi": {"spec_version": "2.4"}}
    with pytest.raises(ClientDisconnect):
        await asyncio.wait_for(response(scope, receive, send), 5)
    assert len(bodies) == 1
    assert bodies[0].startswith(b"ID3")
    assert running.proc.returncode is not None
    assert pool.running == {}


async def test_REVIEW_AUDIO_11_no_ffmpeg_is_501(
    api: Api, monkeypatch: pytest.MonkeyPatch, song: Path, tmp_path: Path
) -> None:
    _worker(api, monkeypatch, song)
    empty = tmp_path / "empty-bin"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))
    r = await api.client.get(URL, params={"profile": "main", "transcode": "1"})
    assert (r.status_code, r.json()["error"]["code"]) == (501, "no_transcoder")
