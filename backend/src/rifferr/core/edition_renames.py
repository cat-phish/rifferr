"""A library copy's edition rename as the named move plans it (F-EDITION-RENAMES
EDITION-RENAMES-7). Kept apart from ``edition_reviews`` so ``core.changeset`` can carry
it without an import cycle. Pure model.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class PlannedEditionRename(BaseModel):
    """One library copy's new title and folder, planned against the current library
    when the move is proposed, and again when it is accepted."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    review_id: str
    album_id: str
    label: str
    old: str = Field(description="The title when the edition review was decided")
    new: str
    current: str | None = Field(
        default=None, description="The copy's title now; None when it is gone"
    )
    src_dir: str = ""
    dst_dir: str = Field(default="", description="Its folder after the rename")
    ai: bool = Field(default=False, description="The suffix came from the AI's answer")
    problems: list[str] = Field(
        default_factory=list[str],
        description="Why accepting the move can't rename this copy now; each names the album",
    )

    def moves(self) -> bool:
        """Whether the copy's folder changes, not only its title."""
        return bool(self.dst_dir) and self.dst_dir != self.src_dir


__all__ = ["PlannedEditionRename"]
