"""Pending Edition reviews as review queue items (F-EDITION-RENAMES, F-REVIEW-QUEUE)."""

from __future__ import annotations

from collections.abc import Callable

from rifferr.api.models import QueueItem
from rifferr.api.state import ServerState
from rifferr.appdb_editions import AppEditionReviews


def queue_items(
    state: ServerState, profile: str | None, run: str | None, workflow: Callable[[str], str | None]
) -> list[QueueItem]:
    """Pending Edition reviews as review queue items (F-REVIEW-QUEUE)."""
    return [
        QueueItem(
            kind="edition",
            id=r.id,
            profile=r.profile,
            run_id=r.run_id,
            workflow=workflow(r.run_id),
            step_id=r.step_id,
            created_at=r.created_at,
            edition_review=r,
        )
        for r in AppEditionReviews(state.db).pending(profile=profile, run_id=run)
    ]
