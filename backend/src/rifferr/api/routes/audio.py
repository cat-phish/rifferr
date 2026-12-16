"""A library item's audio file for the review card player (F-REVIEW-AUDIO).

The server finds the file by item id through the profile's read-only worker
(``items.audio``), the same way ``albums.art`` finds a cover. The client never sends a
path, and the path is never sent back in a header or an error.
"""

from __future__ import annotations

import asyncio
import os
import stat
from pathlib import Path
from typing import Annotated, Any, Final

from fastapi import APIRouter, Query
from fastapi.responses import FileResponse, JSONResponse, Response

from rifferr.api.errors import ApiError, envelope, not_found
from rifferr.api.models import ErrorEnvelope
from rifferr.api.readonly import READ_ONLY_RESPONSES, ask
from rifferr.api.state import State
from rifferr.api.transcode import NoTranscoder, TooManyTranscodes, TranscodeResponse

router = APIRouter(prefix="/api", tags=["review"])

AUDIO_TIMEOUT: Final = 30.0
MEDIA_TYPES: Final = {
    ".flac": "audio/flac",
    ".mp3": "audio/mpeg",
    ".m4a": "audio/mp4",
    ".mp4": "audio/mp4",
    ".aac": "audio/aac",
    ".alac": "audio/mp4",
    ".ogg": "audio/ogg",
    ".oga": "audio/ogg",
    ".opus": "audio/ogg",
    ".wav": "audio/wav",
    ".aif": "audio/aiff",
    ".aiff": "audio/aiff",
    ".wma": "audio/x-ms-wma",
    ".ape": "audio/x-ape",
    ".wv": "audio/x-wavpack",
}
AUDIO_HEADERS: Final = {
    "Cache-Control": "private, no-store",
    "X-Content-Type-Options": "nosniff",
}
_BINARY: Final = {"schema": {"type": "string", "format": "binary"}}
AUDIO_RESPONSE: Final[dict[str, Any]] = {
    "description": "The item's audio file (Range supported: 206 with Content-Range, 416)",
    "content": {"audio/*": _BINARY, "application/octet-stream": _BINARY},
}


def media_type(path: str) -> str:
    """The audio media type from the file extension (REVIEW-AUDIO-6)."""
    return MEDIA_TYPES.get(Path(path).suffix.lower(), "application/octet-stream")


RETRY_AFTER: Final = "2"
"""Seconds the player waits after a ``429`` (REVIEW-AUDIO-10)."""


@router.get(
    "/items/{item_id}/audio",
    response_class=FileResponse,
    responses={
        **READ_ONLY_RESPONSES,
        200: AUDIO_RESPONSE,
        206: AUDIO_RESPONSE,
        429: {"model": ErrorEnvelope},
        501: {"model": ErrorEnvelope},
    },
)
async def item_audio(
    item_id: str,
    profile: str,
    state: State,
    transcode: Annotated[
        bool, Query(description="Stream MP3 made by ffmpeg, without Range (REVIEW-AUDIO-9)")
    ] = False,
    start: Annotated[
        float | None,
        Query(ge=0, allow_inf_nan=False, description="With transcode: start at this second"),
    ] = None,
) -> Response:
    """Stream a library item's audio file with HTTP Range support (REVIEW-AUDIO-6, -7), or
    with ``transcode=1`` as MP3 from ffmpeg (REVIEW-AUDIO-9 to -11)."""
    if start is not None and not transcode:
        raise ApiError(400, "bad_request", "start needs transcode=1")
    result = await ask(
        state,
        profile,
        "items.audio",
        {"item_id": item_id},
        timeout=AUDIO_TIMEOUT,
        timeout_code="query_timeout",
    )
    path = result.get("path")
    if not isinstance(path, str):
        raise not_found(f"audio of item {item_id}")
    try:  # stat here too: the file may have gone since the worker looked
        info = await asyncio.to_thread(os.stat, path)
    except OSError:
        raise not_found(f"audio of item {item_id}") from None
    if not stat.S_ISREG(info.st_mode):
        raise not_found(f"audio of item {item_id}")
    if transcode:
        return await _transcoded(state, profile, path, start, result.get("length"))
    return FileResponse(path, media_type=media_type(path), headers=AUDIO_HEADERS, stat_result=info)


async def _transcoded(
    state: State, profile: str, path: str, start: float | None, length: object
) -> Response:
    if start is not None and isinstance(length, int | float) and start > length:
        raise ApiError(400, "bad_request", "start is past the end of the track")
    try:
        running = await state.transcodes.start(profile, path, start)
    except NoTranscoder:
        raise ApiError(501, "no_transcoder", "ffmpeg is not installed on the server") from None
    except TooManyTranscodes:
        return JSONResponse(
            envelope("too_many_transcodes", "too many tracks are being converted; try again"),
            status_code=429,
            headers={"Retry-After": RETRY_AFTER},
        )
    return TranscodeResponse(running, headers=AUDIO_HEADERS)
