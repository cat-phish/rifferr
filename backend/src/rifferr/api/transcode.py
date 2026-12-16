"""MP3 transcoding for audio the browser can't play (F-REVIEW-AUDIO REVIEW-AUDIO-9 to -11).

The server runs ``ffmpeg`` with a fixed argument list (no shell) and streams its output.
At most ``CAP`` run per profile; each is stopped (SIGTERM, then SIGKILL after
``KILL_GRACE`` seconds) when the response ends or the client goes away.
"""

from __future__ import annotations

import asyncio
import contextlib
import shutil
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Final

import anyio
from starlette.responses import StreamingResponse
from starlette.types import Receive, Scope, Send

CAP: Final = 2
"""ffmpeg processes per profile (REVIEW-AUDIO-10)."""
KILL_GRACE = 2.0
"""Seconds between SIGTERM and SIGKILL (REVIEW-AUDIO-10)."""
CHUNK: Final = 64 * 1024


class NoTranscoder(Exception):
    """No ``ffmpeg`` on ``PATH`` (``501 no_transcoder``, REVIEW-AUDIO-11)."""


class TooManyTranscodes(Exception):
    """The profile already runs ``CAP`` transcodes (``429``, REVIEW-AUDIO-10)."""


def ffmpeg_argv(ffmpeg: str, path: str, start: float | None) -> list[str]:
    """The fixed ffmpeg argument list (REVIEW-AUDIO-9). ``path`` is only the ``-i`` value."""
    seek = ["-ss", f"{start:.3f}"] if start is not None else []
    return [
        ffmpeg,
        "-nostdin",
        "-hide_banner",
        "-loglevel",
        "error",
        *seek,
        "-i",
        path,
        "-map",
        "0:a:0",
        "-vn",
        "-c:a",
        "libmp3lame",
        "-b:a",
        "192k",
        "-f",
        "mp3",
        "pipe:1",
    ]


async def stop(proc: asyncio.subprocess.Process) -> None:
    """SIGTERM, then SIGKILL if it is still running after ``KILL_GRACE`` seconds."""
    if proc.returncode is not None:
        return
    with contextlib.suppress(ProcessLookupError):
        proc.terminate()
    try:
        await asyncio.wait_for(proc.wait(), KILL_GRACE)
    except TimeoutError:
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
        await proc.wait()


@dataclass
class Transcodes:
    """Running transcodes per profile, for the cap (REVIEW-AUDIO-10)."""

    cap: int = CAP
    running: dict[str, int] = field(default_factory=dict[str, int])

    async def start(self, profile: str, path: str, start: float | None) -> Transcode:
        ffmpeg = shutil.which("ffmpeg")
        if ffmpeg is None:
            raise NoTranscoder
        if self.running.get(profile, 0) >= self.cap:
            raise TooManyTranscodes
        self.running[profile] = self.running.get(profile, 0) + 1
        try:
            proc = await asyncio.create_subprocess_exec(
                *ffmpeg_argv(ffmpeg, path, start),
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
        except OSError:
            self._release(profile)
            raise NoTranscoder from None
        return Transcode(self, profile, proc)

    def _release(self, profile: str) -> None:
        left = self.running.get(profile, 0) - 1
        if left > 0:
            self.running[profile] = left
        else:
            self.running.pop(profile, None)


@dataclass
class Transcode:
    """One running ffmpeg; ``close`` stops it and frees its slot, once."""

    owner: Transcodes
    profile: str
    proc: asyncio.subprocess.Process
    closed: bool = False

    async def chunks(self) -> AsyncIterator[bytes]:
        assert self.proc.stdout is not None
        while chunk := await self.proc.stdout.read(CHUNK):
            yield chunk

    async def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        try:
            await stop(self.proc)
        finally:
            self.owner._release(self.profile)  # pyright: ignore[reportPrivateUsage]


class TranscodeResponse(StreamingResponse):
    """MP3 stream of a running transcode. However the response ends (finished, client
    gone, error), the ffmpeg process is stopped (REVIEW-AUDIO-10)."""

    def __init__(self, transcode: Transcode, headers: dict[str, str]) -> None:
        super().__init__(transcode.chunks(), media_type="audio/mpeg", headers=headers)
        self.transcode = transcode

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            with anyio.CancelScope(shield=True):
                await self.transcode.close()
