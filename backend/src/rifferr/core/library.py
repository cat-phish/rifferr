"""Pure data models for the Library hub (F-LIBRARY-HUB): stats, duplicates, path drift,
prune previews."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from heapq import nsmallest
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from rifferr.core.changeset import FieldName
from rifferr.core.selection import Scope
from rifferr.core.snapshot import FieldValue

_FORBID = ConfigDict(extra="forbid")
_FROZEN = ConfigDict(frozen=True, extra="forbid")

DuplicateScope = Literal["album", "mb_albumid", "item", "loose"]


InputKind = Literal["text", "list", "number", "boolean"]


def collect_fields(rows: Iterable[dict[str, FieldValue]]) -> dict[str, InputKind]:
    """Keep only names and input kinds, even for a whole-library selection."""
    result: dict[str, InputKind] = {}
    for row in rows:
        for field, value in row.items():
            if field in result or value in (None, "", []):
                continue
            if isinstance(value, list):
                result[field] = "list"
            elif isinstance(value, bool):
                result[field] = "boolean"
            elif isinstance(value, (int, float)):
                result[field] = "number"
            else:
                result[field] = "text"
    return result


class FieldValues(BaseModel):
    rule_values: list[str]
    values: list[str]


class ValueQuery(BaseModel):
    """One tag in one scope, matched as literal text (FIELD-SUGGEST-2, -3)."""

    model_config = _FROZEN

    field: FieldName
    scope: Scope
    q: str = ""
    limit: int = Field(default=20, ge=1, le=20)

    def ranked(self, values: Iterable[FieldValue]) -> list[str]:
        needle = self.q.casefold()
        counts = Counter(
            entry
            for value in values
            for entry in (value if isinstance(value, list) else [value])
            if isinstance(entry, str) and entry.strip() and needle in entry.casefold()
        )
        return nsmallest(self.limit, counts, key=lambda v: (-counts[v], v.casefold(), v))


class FormatCount(BaseModel):
    """Album and track counts for one audio format (LIBRARY-HUB-4)."""

    model_config = _FROZEN

    format: str
    albums: int
    items: int


class RecentAlbum(BaseModel):
    """Lightweight summary of a recently added album (LIBRARY-HUB-4)."""

    model_config = _FROZEN

    id: str
    albumartist: str = ""
    album: str = ""
    year: int | None = None
    format: str | None = None
    added: float | None = None
    has_art: bool = False
    item_count: int = 0


class LibraryAttention(BaseModel):
    """Counts of albums needing attention, for quick filter chips (LIBRARY-HUB-4)."""

    model_config = _FROZEN

    missing_art: int = 0
    missing_year: int = 0
    missing_genre: int = 0


class LibraryStats(BaseModel):
    """Summary of a profile's music library, read without disk I/O (LIBRARY-HUB-4)."""

    model_config = _FROZEN

    albums: int = 0
    items: int = 0
    artists: int = 0
    total_length: float = Field(default=0.0, description="Total track duration in seconds")
    formats: list[FormatCount] = Field(default_factory=list[FormatCount])
    recent: list[RecentAlbum] = Field(default_factory=list[RecentAlbum])
    attention: LibraryAttention = Field(default_factory=LibraryAttention)
    plugins: list[str] = Field(
        default_factory=list[str], description="Backend plugins loaded for this profile"
    )
    db_initialized: bool = Field(
        default=True,
        description="False when the library database has not been created yet (LIBRARY-HUB-1)",
    )


class DuplicateEntry(BaseModel):
    """One album or item in a duplicate group (LIBRARY-HUB-5)."""

    model_config = _FROZEN

    id: str
    album_id: str
    label: str
    year: int | None = None
    format: str | None = None
    bitrate: int | None = None
    path: str | None = None
    item_count: int = 0


class DuplicateGroup(BaseModel):
    """Two or more albums or items sharing a key (LIBRARY-HUB-5)."""

    model_config = _FROZEN

    key: str
    entries: list[DuplicateEntry]


class DriftedAlbum(BaseModel):
    """An album whose files do not match the configured path formats (LIBRARY-HUB-6)."""

    model_config = _FROZEN

    id: str
    label: str
    current_dir: str
    expected_dir: str
    item_count: int
    drifted_files: int


class PathDriftResult(BaseModel):
    """Preview of albums whose paths differ from the backend's path formats (LIBRARY-HUB-6)."""

    model_config = _FROZEN

    checked: int = 0
    drifted: int = 0
    truncated: bool = False
    albums: list[DriftedAlbum] = Field(default_factory=list[DriftedAlbum])
    outside: list[DriftedAlbum] = Field(
        default_factory=list[DriftedAlbum],
        description="Albums outside the library folder (or still in another run): listed, "
        "never moved (LIBRARY-HUB-24)",
    )


class PruneScanAlbum(BaseModel):
    """One album with all or some files missing from disk (LIBRARY-HUB-7)."""

    model_config = _FROZEN

    id: str
    label: str
    path: str | None = None
    item_count: int
    missing_count: int


class PruneScanResult(BaseModel):
    """Preview of library entries whose files are missing from disk (LIBRARY-HUB-7)."""

    model_config = _FROZEN

    checked: int = 0
    missing: list[PruneScanAlbum] = Field(default_factory=list[PruneScanAlbum])
    partial: list[PruneScanAlbum] = Field(default_factory=list[PruneScanAlbum])
