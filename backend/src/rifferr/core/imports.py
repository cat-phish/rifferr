"""Import decisions (F-IMPORT-UI): albums an import asks about, and the answers.

Backend-neutral data: a backend's lookup produces ``ImportQuestion``s with candidates,
the engine stores them as ``ImportDecision``s, and a later apply imports the folder with
the chosen ``ImportAction``. Pure: no beets, no filesystem.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Final, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from rifferr.core.changeset import ProposedFieldChange, ProposedTargetChange, TargetRef
from rifferr.core.covers import web_url_or_none
from rifferr.core.editions import EditionVerdict
from rifferr.core.snapshot import AlbumSnapshot, FieldValue

ImportDecisionKind = Literal["match", "duplicate"]
ImportDecisionState = Literal["pending", "applied", "skipped", "cancelled"]
ImportAction = Literal["candidate", "asis", "skip", "keep", "remove", "merge"]
TimeoutAction = Literal["skip", "asis"]

#: Actions for kind ``match`` and for kind ``duplicate`` (IMPORT-UI-3, -8).
MATCH_ACTIONS: Final = frozenset({"candidate", "asis", "skip"})
DUPLICATE_ACTIONS: Final = frozenset({"skip", "keep", "remove", "merge"})

#: Limits on lookup input (IMPORT-UI-9).
MAX_LOOKUP_IDS: Final = 10
MAX_LOOKUP_TEXT: Final = 200

_FROZEN = ConfigDict(frozen=True, extra="forbid")


class FolderItem(BaseModel):
    """One file of the folder as it is now: its tags before any match."""

    model_config = _FROZEN

    path: str
    format: str | None = None
    length: float | None = Field(default=None, description="Seconds")
    tags: dict[str, FieldValue] = Field(default_factory=dict[str, FieldValue])


class TrackMatch(BaseModel):
    """How one file maps to a candidate's track."""

    model_config = _FROZEN

    item: str = Field(description="The file's path")
    title_before: str | None = None
    title_after: str | None = None
    track: int | None = Field(default=None, description="The candidate's track number")
    length: float | None = Field(default=None, description="The candidate track's seconds")
    track_before: int | None = Field(default=None, description="The file's track number now")
    length_before: float | None = Field(default=None, description="The file's seconds")
    artist_before: str | None = None
    artist_after: str | None = None
    penalties: list[str] = Field(
        default_factory=list[str],
        description="What the backend counts as different for this track, e.g. "
        "track_title, track_length, track_index (UI-REFRESH-19)",
    )


class FieldComparison(BaseModel):
    """One album-level field as the folder has it now and as the candidate has it
    (UI-REFRESH-18). beets compares the folder's most common value per field."""

    model_config = _FROZEN

    field: str = Field(description="The backend's name for it, e.g. country, media, data_source")
    current: str | None = None
    candidate: str | None = None
    penalized: bool = Field(description="Whether the backend's distance has a penalty for it")


class MatchThresholds(BaseModel):
    """The backend's limits for a strong and a medium match, as distances (F-UI-REFRESH
    UI-REFRESH-6). beets: ``match.strong_rec_thresh`` and ``match.medium_rec_thresh``."""

    model_config = _FROZEN

    strong: float = Field(ge=0, le=1)
    medium: float = Field(ge=0, le=1)


class ExtraNumber(BaseModel):
    """Where a file the release doesn't list goes when its match is imported
    (F-IMPORT-EXTRAS IMPORT-EXTRAS-2, -5)."""

    model_config = _FROZEN

    item: str = Field(description="The file's path")
    disc: int | None = Field(description="Its disc: the release's last; none on one-disc releases")
    track: int


#: Flexible attribute on the files a match imported that its release doesn't list
#: (IMPORT-EXTRAS-3). Not ``rf_``: those names are computed album facts (ALBUM-FACTS-5).
NOT_ON_RELEASE: Final = "not_on_release"


def _number(value: object) -> int:
    try:
        return int(value)  # type: ignore[call-overload]
    except (TypeError, ValueError):
        return 0


def extras_start(matched: Sequence[tuple[object, object]]) -> tuple[int, int]:
    """The last disc of the matched tracks (0: no disc numbers) and its last track number,
    from their ``(disc, track)`` pairs (IMPORT-EXTRAS-2)."""
    pairs = [(_number(d), _number(t)) for d, t in matched]
    disc = max((d for d, _ in pairs), default=0)
    track = max((t for d, t in pairs if d == disc), default=0)
    return disc, track


def extras_rationale(count: int) -> str:
    files = "1 file isn't" if count == 1 else f"{count} files aren't"
    return f"{files} on the matched release: numbered after its last track (IMPORT-EXTRAS-2)"


def extras_numbering(album: AlbumSnapshot, extra_ids: Sequence[str]) -> list[ProposedTargetChange]:
    """IMPORT-EXTRAS-2, -3: number the files the release doesn't list after its last track,
    on its last disc, in the given order; every track on that disc counts the files on it
    (``tracktotal``); mark the extras ``not_on_release``. Nothing when every file matched."""
    extras = set(extra_ids)
    by_id = {i.id: i for i in album.items}
    order = [by_id[i] for i in extra_ids if i in by_id]
    matched = [i for i in album.items if i.id not in extras]
    if not order or not matched:
        return []
    disc, last = extras_start([(i.fields.get("disc"), i.fields.get("track")) for i in matched])
    on_disc = [i for i in matched if _number(i.fields.get("disc")) == disc]
    total = len(on_disc) + len(order)
    out: list[ProposedTargetChange] = []

    def target(item_id: str, changes: dict[str, FieldValue]) -> ProposedTargetChange:
        return ProposedTargetChange(
            target=TargetRef(scope="item", id=item_id),
            changes=[ProposedFieldChange(field=k, new=v) for k, v in changes.items()],
        )

    for item in on_disc:
        out.append(target(item.id, {"tracktotal": total}))
    for n, item in enumerate(order, start=1):
        changes: dict[str, FieldValue] = {"track": last + n, "tracktotal": total}
        if disc:
            changes["disc"] = disc
        changes[NOT_ON_RELEASE] = "1"  # a flexible attribute without a type: text
        out.append(target(item.id, changes))
    return out


class ImportCandidate(BaseModel):
    """One match the backend's lookup found, in the backend's order (IMPORT-UI-2, -4)."""

    model_config = _FROZEN

    id: str = Field(description="'<data_source>:<album id>', stable across lookups")
    source: str
    artist: str = ""
    album: str = ""
    year: int | None = None
    country: str | None = None
    label: str | None = None
    catalognum: str | None = None
    media: str | None = None
    tracks: int = 0
    distance: float = Field(ge=0, le=1, description="0 is a perfect match")
    penalties: list[str] = Field(default_factory=list[str])
    fields: list[FieldComparison] = Field(
        default_factory=list[FieldComparison],
        description="Album fields that differ or carry a penalty (UI-REFRESH-18)",
    )
    mapping: list[TrackMatch] = Field(default_factory=list[TrackMatch])
    missing: list[str] = Field(
        default_factory=list[str], description="Candidate tracks without a file"
    )
    unmatched: list[str] = Field(
        default_factory=list[str], description="Files without a candidate track"
    )
    extras_as: list[ExtraNumber] = Field(
        default_factory=list[ExtraNumber],
        description="Where the unmatched files go if this match is imported (IMPORT-EXTRAS-5)",
    )
    url: str | None = None

    @field_validator("url")
    @classmethod
    def _web_link_only(cls, v: str | None) -> str | None:
        return web_url_or_none(v)  # SEC-44


class ImportQuestion(BaseModel):
    """What an import in ``auto``/``interactive`` mode asks about one album folder."""

    model_config = _FROZEN

    kind: ImportDecisionKind
    path: str
    fingerprint: str = Field(description="Of the folder's files, to detect changes")
    items: list[FolderItem] = Field(default_factory=list[FolderItem])
    candidates: list[ImportCandidate] = Field(default_factory=list[ImportCandidate])
    duplicates: list[AlbumSnapshot] = Field(
        default_factory=list[AlbumSnapshot], description="Kind duplicate: the albums it duplicates"
    )


class ImportDecision(BaseModel):
    """A stored import question and, once answered, its answer (IMPORT-UI-4, -12)."""

    model_config = ConfigDict(extra="forbid")

    id: str
    profile: str
    run_id: str
    step_id: str
    kind: ImportDecisionKind
    path: str
    fingerprint: str
    items: list[FolderItem] = Field(default_factory=list[FolderItem])
    candidates: list[ImportCandidate] = Field(default_factory=list[ImportCandidate])
    duplicates: list[AlbumSnapshot] = Field(default_factory=list[AlbumSnapshot])
    lookup_problem: str | None = Field(
        default=None,
        description="Why the backend can't find candidates at all, e.g. no metadata source "
        "plugin loaded (IMPORT-UI-20); the queue shows it instead of 'no candidates'",
    )
    match_thresholds: MatchThresholds | None = Field(
        default=None,
        description="Distances up to which the backend calls a match strong or medium, for "
        "coloring candidates (UI-REFRESH-6); null when the backend has none",
    )
    options: dict[str, str | bool] = Field(default_factory=dict[str, str | bool])
    set_fields: dict[str, str] = Field(default_factory=dict[str, str])
    source_field: str | None = Field(
        default=None, description="The step's source_field, used when applied (BEETS-IMPORT-21)"
    )
    edition: EditionVerdict | None = Field(
        default=None,
        description="Kind duplicate: how the copies differ, by the profile's edition rules "
        "(EDITION-COMPARE-6); null without rules",
    )
    state: ImportDecisionState = "pending"
    error: str | None = None
    created_at: datetime
    deadline: datetime | None = None
    on_timeout: TimeoutAction = "skip"
    action: ImportAction | None = None
    candidate_id: str | None = None
    decided_by: str | None = None
    decided_at: datetime | None = None
    note: str | None = None
    album_id: str | None = None
    suffixes: dict[str, str] | None = Field(
        default=None,
        description="Keep both's suffixes saved for the album's later Edition review, keyed by "
        "album id; an empty one stays (EDITION-RENAMES-4)",
    )

    @property
    def lane_key(self) -> str:
        return pending_key(self.id)

    def allows(self, action: str) -> bool:
        return action in (MATCH_ACTIONS if self.kind == "match" else DUPLICATE_ACTIONS)


def pending_key(decision_id: str) -> str:
    """The lane of an album not imported yet (C-LANES LANES-14)."""
    return f"pending:{decision_id}"


def merge_candidates(
    known: list[ImportCandidate], found: list[ImportCandidate]
) -> list[ImportCandidate]:
    """``known`` plus the candidates of ``found`` not listed yet (IMPORT-UI-9)."""
    seen = {c.id for c in known}
    return [*known, *(c for c in found if c.id not in seen)]


class ImportApplyError(RuntimeError):
    """Applying a decision failed; the decision stays pending (IMPORT-UI-11, -13)."""


__all__ = [
    "DUPLICATE_ACTIONS",
    "MATCH_ACTIONS",
    "MAX_LOOKUP_IDS",
    "MAX_LOOKUP_TEXT",
    "NOT_ON_RELEASE",
    "ExtraNumber",
    "FolderItem",
    "ImportAction",
    "ImportApplyError",
    "ImportCandidate",
    "ImportDecision",
    "ImportDecisionKind",
    "ImportDecisionState",
    "ImportQuestion",
    "TimeoutAction",
    "TrackMatch",
    "extras_numbering",
    "extras_rationale",
    "extras_start",
    "merge_candidates",
    "pending_key",
]
