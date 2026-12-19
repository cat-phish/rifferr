"""What an AI request sends about an album: its ``with.ai.context`` entries (AI-SUGGEST-2,
-16). Shared by choice suggestions and review questions (F-REVIEW-ASK)."""

from __future__ import annotations

from collections import Counter
from typing import Annotated, Final

from pydantic import AfterValidator, JsonValue

from rifferr.core.changeset import FIELD_NAME
from rifferr.core.snapshot import AlbumSnapshot, FieldValue

#: ``with.ai.context`` entry prefix for a track field (AI-SUGGEST-16).
TRACKS_PREFIX: Final = "tracks."
#: Distinct track values sent per entry; the rest become "and N more" (fixed, AI-SUGGEST-16).
TRACK_VALUES_MAX: Final = 20


def _context_field(entry: str) -> str:
    if not FIELD_NAME.fullmatch(entry.removeprefix(TRACKS_PREFIX)):
        raise ValueError(
            f"context entry {entry!r} must be a field name or tracks.<field> "
            f"(field names match {FIELD_NAME.pattern})"
        )
    return entry


#: An album field, or ``tracks.<field>`` for the values across the tracks (AI-SUGGEST-16).
ContextField = Annotated[str, AfterValidator(_context_field)]


def track_values(album: AlbumSnapshot, field: str) -> list[str]:
    """Distinct values of an item field across the tracks, most tracks first (AI-SUGGEST-16)."""
    counts: Counter[str] = Counter()
    for item in album.items:  # already in disc/track order
        raw = item.path if field == "path" else item.fields.get(field)
        values = raw if isinstance(raw, list) else [raw]
        texts = [str(v) for v in values if v is not None and str(v)]
        counts.update(list(dict.fromkeys(texts)))  # once per track
    ranked = [v for v, _ in counts.most_common()]  # stable: ties keep first-seen order
    more = len(ranked) - TRACK_VALUES_MAX
    return ranked[:TRACK_VALUES_MAX] + ([f"and {more} more"] if more > 0 else [])


def json_value(value: FieldValue) -> JsonValue:
    """A field value as sent to the AI: lists as strings, other values as they are."""
    return [str(v) for v in value] if isinstance(value, list) else value


def ai_context(album: AlbumSnapshot, fields: list[str]) -> dict[str, JsonValue]:
    """An AI request's ``context``: album values typed, ``tracks.<field>`` as track values."""
    out: dict[str, JsonValue] = {}
    for f in fields:
        if f.startswith(TRACKS_PREFIX):
            out[f] = list[JsonValue](track_values(album, f.removeprefix(TRACKS_PREFIX)))
            continue
        out[f] = json_value(album.fields.get(f))
    return out
