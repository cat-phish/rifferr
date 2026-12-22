"""Edition reviews of a run's albums (F-EDITION-RENAMES EDITION-RENAMES-2 .. -7).

A run-scoped ``library.editions`` step opens one ``EditionReview`` for each run album that
has another copy in the library. It holds only that album's lane. Its decision gives the
run album a new title at once and queues the library copies' new titles as pending
renames, which the named ``library.move`` step executes later. Pure models and rules.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from rifferr.core.editions import EditionFacts, EditionVerdict
from rifferr.core.search_links import SearchLinkGroup

EditionReviewState = Literal["pending", "applied", "kept", "failed", "cancelled"]
EditionDecision = Literal["apply", "keep", "fail"]
EditionRenameState = Literal["pending", "applied", "dropped"]
#: The one field an edition rename changes (the spec's Non-goals).
TITLE = "album"


class EditionRename(BaseModel):
    """A library copy's new title, waiting for the named move (EDITION-RENAMES-6)."""

    model_config = ConfigDict(extra="forbid")

    album_id: str
    label: str
    old: str = Field(description="The title the copy had when the review was decided")
    new: str
    move_step_id: str = Field(description="The library.move step that executes it")
    ai: bool = Field(default=False, description="The suffix came from the AI's answer")
    state: EditionRenameState = "pending"
    applied_ids: list[str] = Field(
        default_factory=list[str],
        description="ChangeSet ids (title and folder move) created when the move ran it",
    )
    move_changeset_id: str | None = Field(
        default=None, description="The run album's move ChangeSet it went with (undo unit)"
    )


class EditionRequest(BaseModel):
    """What a step asks the engine to store (``ctx.request_edition``)."""

    model_config = ConfigDict(extra="forbid")

    album_id: str = Field(description="The run album the review holds")
    label: str
    copies: list[EditionFacts] = Field(
        description="The run album first, then each other library copy; ``copy`` is the "
        "album id. Fields are kept so search links resolve at serve time (F-SEARCH-LINKS)"
    )
    verdict: EditionVerdict
    suffixes: dict[str, str] = Field(
        default_factory=dict[str, str],
        description="Prefilled suffix per copy: the AI label's, else the rules' "
        "(EDITION-RENAMES-3)",
    )
    possible_duplicate: bool = Field(
        default=False, description="Titles differ: maybe not two copies of one release"
    )
    move_with: str = Field(description="The later library.move step id (EDITION-RENAMES-6)")
    kept: dict[str, str] = Field(
        default_factory=dict[str, str],
        description="Suffixes Keep both saved per copy; they fill the boxes over the prefill, "
        "an empty one included (EDITION-RENAMES-4)",
    )
    rules: str = Field(description="Edition rules file, relative to the profile folder")


class EditionReview(EditionRequest):
    """A stored edition review (Interfaces: ``EditionReview``)."""

    id: str
    profile: str
    run_id: str
    step_id: str
    state: EditionReviewState = "pending"
    created_at: datetime
    decided_by: str | None = None
    decided_at: datetime | None = None
    changeset_id: str | None = Field(
        default=None, description="The run album's title ChangeSet an Apply renames made"
    )
    renames: list[EditionRename] = Field(default_factory=list[EditionRename])
    search_link_groups: list[SearchLinkGroup] = Field(
        default_factory=list[SearchLinkGroup],
        description="The profile's artist and release link lists, filled when served "
        "(EDITION-RENAMES-3, SEARCH-LINKS-6)",
    )
    search_albums: dict[str, str] = Field(
        default_factory=dict[str, str],
        description="Each copy's album name for searches, filled when served (SEARCH-LINKS-11)",
    )

    def hold_key(self) -> str:
        return self.album_id


class EditionChoiceError(ValueError):
    """A suffix map that doesn't fit the review (a copy it doesn't show)."""


def _title(facts: EditionFacts) -> str:
    value = facts.fields.get(TITLE)
    return value if isinstance(value, str) else ""


def prefill(verdict: EditionVerdict) -> dict[str, str]:
    """Each copy's suffix box: the AI label's suffix, else the rules' (EDITION-RENAMES-3)."""
    out = {c.copy_id: c.suffix or "" for c in verdict.copies}
    for answer in verdict.ai or []:
        if answer.label is not None:  # an AI label replaces the rules' (LIBRARY-EDITIONS-4)
            out[answer.copy_id] = answer.suffix or ""
    return out


def from_ai(verdict: EditionVerdict, copy: str, suffix: str) -> str | None:
    """The AI's reason when ``suffix`` is the AI's answer for ``copy``, else None."""
    for answer in verdict.ai or []:
        if answer.copy_id == copy and answer.label is not None and answer.suffix == suffix:
            return answer.reason
    return None


def planned_titles(review: EditionReview, suffixes: Mapping[str, str]) -> dict[str, str]:
    """Copy id -> new title for Apply renames (EDITION-RENAMES-5). A blank or missing
    suffix leaves that copy alone, and so does a suffix its title already ends with."""
    titles = {c.copy_id: _title(c) for c in review.copies}
    unknown = sorted(set(suffixes) - set(titles))
    if unknown:
        raise EditionChoiceError(f"not a copy of this review: {', '.join(unknown)}")
    out: dict[str, str] = {}
    for copy, suffix in suffixes.items():
        if suffix.strip() and not titles[copy].endswith(suffix):
            out[copy] = titles[copy] + suffix
    return out
