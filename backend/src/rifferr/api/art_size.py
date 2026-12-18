"""Resized cover art for the art routes (LIBRARY-HUB-3, REVIEW-POLISH-8)."""

from __future__ import annotations

import asyncio
import contextlib
import io
from typing import Annotated

from fastapi import Query


def make_thumb(data: bytes, max_side: int = 128) -> bytes:
    """Resize cover art to at most ``max_side`` px on the longest side (LIBRARY-HUB-3)."""
    from PIL import Image

    with Image.open(io.BytesIO(data)) as img:
        if max(img.size) <= max_side:
            return data
        fmt = "PNG" if img.format == "PNG" else "JPEG"
        copy = img.copy()
        copy.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
        if fmt == "JPEG" and copy.mode not in ("RGB", "L"):
            copy = copy.convert("RGB")
        buf = io.BytesIO()
        if fmt == "JPEG":
            copy.save(buf, format="JPEG", quality=82, optimize=True)
        else:
            copy.save(buf, format="PNG", optimize=True)
        return buf.getvalue()


#: ``size`` query of the art routes: the longest side, in px (REVIEW-POLISH-8).
ArtSize = Annotated[
    int | None,
    Query(ge=64, le=1200, description="Resize the longest side to at most this many px"),
]


def art_side(thumb: bool, size: int | None) -> int | None:
    """The longest side to serve: ``size``, else 128 for ``thumb``, else the original."""
    return size if size is not None else 128 if thumb else None


def art_etag(sha: str, side: int | None) -> str:
    return f'"{sha}"' if side is None else f'"{sha}-thumb"' if side == 128 else f'"{sha}-{side}"'


async def resized(data: bytes, side: int | None) -> bytes:
    if side is None:
        return data
    # fall back to original if Pillow can't decode a valid-header edge case
    with contextlib.suppress(Exception):
        return await asyncio.to_thread(make_thumb, data, side)
    return data
