"""Pending Edition reviews as review queue items (F-EDITION-RENAMES, F-REVIEW-QUEUE)."""

from __future__ import annotations

from collections.abc import Callable

from rifferr.api.models import QueueItem
from rifferr.api.state import ServerState
from rifferr.appdb_editions import AppEditionReviews
from rifferr.core.edition_reviews import TITLE, EditionReview
from rifferr.core.profile import Profile
from rifferr.core.search_name import search_name
from rifferr.search_names import profile_patterns

#: The built-in link lists the card shows for each copy (EDITION-RENAMES-3, SEARCH-LINKS-3).
LINK_LISTS = ["artist", "release"]


def served(
    state: ServerState,
    review: EditionReview,
    cache: dict[str, tuple[Profile, list[str]] | None] | None = None,
) -> EditionReview:
    """The review as served: link lists and each copy's search name from the profile now
    (SEARCH-LINKS-6, -11). A profile that no longer loads serves no links."""
    found = profile_patterns(state.config_root, review.profile, {} if cache is None else cache)
    if found is None:
        return review
    titles = {c.copy_id: c.fields.get(TITLE) for c in review.copies}
    names = {k: search_name(v, found[1]) for k, v in titles.items() if isinstance(v, str)}
    groups = found[0].choices.link_groups(LINK_LISTS)
    return review.model_copy(update={"search_link_groups": groups, "search_albums": names})


def queue_items(
    state: ServerState, profile: str | None, run: str | None, workflow: Callable[[str], str | None]
) -> list[QueueItem]:
    """Pending Edition reviews as review queue items (F-REVIEW-QUEUE)."""
    cache: dict[str, tuple[Profile, list[str]] | None] = {}
    return [
        QueueItem(
            kind="edition",
            id=r.id,
            profile=r.profile,
            run_id=r.run_id,
            workflow=workflow(r.run_id),
            step_id=r.step_id,
            created_at=r.created_at,
            edition_review=served(state, r, cache),
        )
        for r in AppEditionReviews(state.db).pending(profile=profile, run_id=run)
    ]
