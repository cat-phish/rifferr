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
    state: EditionRenameState = "pending"
    applied_ids: list[str] = Field(
        default_factory=list[str],
        description="ChangeSet ids (title and folder move) created when the move ran it",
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

    def hold_key(self) -> str:
        return self.album_id


class EditionChoiceError(ValueError):
    """A suffix map that doesn't fit the review (a copy it doesn't show)."""


def _title(facts: EditionFacts) -> str:
    value = facts.fields.get(TITLE)
    return value if isinstance(value, str) else ""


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
