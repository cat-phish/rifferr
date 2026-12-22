"""Edition reviews on the engine side (F-EDITION-RENAMES EDITION-RENAMES-2)."""

from __future__ import annotations

from typing import Protocol

from rifferr.core.edition_reviews import EditionReview


class EditionReviewStore(Protocol):
    """Persisted edition reviews. The app DB in the worker."""

    def add(self, review: EditionReview) -> None: ...

    def get(self, review_id: str) -> EditionReview | None: ...

    def with_pending_renames(
        self, profile: str, *, album_id: str | None = None, move_step_id: str | None = None
    ) -> list[EditionReview]: ...


class InMemoryEditionStore:
    def __init__(self) -> None:
        self.items: dict[str, EditionReview] = {}

    def add(self, review: EditionReview) -> None:
        if review.id in self.items:
            raise ValueError(f"edition review {review.id} exists")
        self.items[review.id] = review

    def get(self, review_id: str) -> EditionReview | None:
        return self.items.get(review_id)

    def with_pending_renames(
        self, profile: str, *, album_id: str | None = None, move_step_id: str | None = None
    ) -> list[EditionReview]:
        return [
            r
            for r in self.items.values()
            if r.profile == profile
            and r.state == "applied"
            and album_id in (None, r.album_id)
            and move_step_id in (None, r.move_with)
            and any(x.state == "pending" for x in r.renames)
        ]
