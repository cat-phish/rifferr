"""Edition reviews on the engine side (F-EDITION-RENAMES EDITION-RENAMES-2)."""

from __future__ import annotations

from typing import Protocol

from rifferr.core.edition_reviews import EditionReview


class EditionReviewStore(Protocol):
    """Persisted edition reviews. The app DB in the worker."""

    def add(self, review: EditionReview) -> None: ...

    def get(self, review_id: str) -> EditionReview | None: ...


class InMemoryEditionStore:
    def __init__(self) -> None:
        self.items: dict[str, EditionReview] = {}

    def add(self, review: EditionReview) -> None:
        if review.id in self.items:
            raise ValueError(f"edition review {review.id} exists")
        self.items[review.id] = review

    def get(self, review_id: str) -> EditionReview | None:
        return self.items.get(review_id)
