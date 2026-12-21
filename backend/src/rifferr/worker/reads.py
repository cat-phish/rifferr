"""Read-only worker lookups for tag suggestions, cover art and audio (WORKER-11)."""

from __future__ import annotations

import os
import stat

from pydantic import JsonValue

from rifferr.backends.base import LibraryBackend, QueryError
from rifferr.choice_rules import suggestion_labels
from rifferr.core.library import FieldValues, ValueQuery
from rifferr.core.profile import Profile
from rifferr.core.selection import Selection


class RequestFailed(Exception):
    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(message)


def field_values(
    profile: Profile, backend: LibraryBackend, query: ValueQuery
) -> dict[str, JsonValue]:
    try:
        values = backend.field_values(query)
    except QueryError as exc:
        raise RequestFailed("bad_query", str(exc)) from None
    labels = suggestion_labels(profile.root, query.field, query.q) if values is not None else []
    return FieldValues(rule_values=labels, values=values or []).model_dump(mode="json")


def album_art(backend: LibraryBackend, request: dict[str, JsonValue]) -> dict[str, JsonValue]:
    """An album's art file and sha256 without loading items (COVERS-SEARCH-22, LIBRARY-HUB-3)."""
    payload = request.get("payload")
    album_id = payload.get("album_id") if isinstance(payload, dict) else None
    if not isinstance(album_id, str) or not album_id:
        raise RequestFailed("bad_request", "album_id is required")
    try:
        path, sha = backend.album_art_info(album_id)
    except KeyError:
        raise RequestFailed("not_found", f"album {album_id} not found") from None
    except QueryError as exc:
        raise RequestFailed("bad_query", str(exc)) from None
    return {
        "sha256": sha if isinstance(sha, str) else None,
        "path": path if isinstance(path, str) and isinstance(sha, str) else None,
    }


def item_audio(backend: LibraryBackend, request: dict[str, JsonValue]) -> dict[str, JsonValue]:
    """The path the library stores for ``payload.item_id``, with its size, modification
    time and ``length`` (F-REVIEW-AUDIO REVIEW-AUDIO-6, -9). ``not_found`` for an unknown
    id or a path that isn't a regular file. Error messages never carry the path (REVIEW-AUDIO-7)."""
    payload = request.get("payload")
    item_id = payload.get("item_id") if isinstance(payload, dict) else None
    if not isinstance(item_id, str) or not item_id:
        raise RequestFailed("bad_request", "item_id is required")
    missing = RequestFailed("not_found", f"audio of item {item_id} not found")
    try:
        albums = backend.query(Selection(scope="item", ids=(item_id,)))
    except (QueryError, KeyError, ValueError):
        raise missing from None
    item = next((i for a in albums for i in a.items if i.id == item_id), None)
    if item is None or not item.path:
        raise missing
    path = item.path
    try:
        info = os.stat(path)
    except OSError:
        raise missing from None
    if not stat.S_ISREG(info.st_mode):
        raise missing
    length = item.fields.get("length")
    return {
        "path": path,
        "size": info.st_size,
        "mtime": info.st_mtime,
        # seconds, so a transcode's ``start`` can be checked (REVIEW-AUDIO-9)
        "length": float(length) if isinstance(length, int | float) else None,
    }
