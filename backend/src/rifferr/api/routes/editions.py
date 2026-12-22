"""Edition reviews of a run's albums (F-EDITION-RENAMES Interfaces).

``GET /api/editions/{id}`` returns a review, ``POST .../decision`` queues Apply renames,
Keep names or Fail album, and ``POST .../compare`` queues Compare again or Ask AI. Pending
reviews also appear in the review queue as kind ``edition`` (``api/edition_queue.py``).
"""

from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter
from pydantic import Field, StringConstraints

from rifferr.api.edition_queue import served
from rifferr.api.errors import ERROR_RESPONSES, ApiError, not_found
from rifferr.api.models import JobQueued, _Model  # pyright: ignore[reportPrivateUsage]
from rifferr.api.state import ServerState, State
from rifferr.appdb_editions import AppEditionReviews, EditionBusyError, EditionResolvedError
from rifferr.core.edition_reviews import EditionDecision, EditionReview
from rifferr.worker import review_jobs

router = APIRouter(prefix="/api", tags=["review"])
DECIDER = "ui"

Suffix = Annotated[str, StringConstraints(max_length=200)]


class EditionDecisionBody(_Model):
    """Apply renames (``apply``), Keep names (``keep``) or Fail album (``fail``).
    ``suffixes`` is keyed by the review's copies; without it, Apply renames uses the
    prefilled suffixes. A blank suffix leaves that copy alone (EDITION-RENAMES-5)."""

    decision: EditionDecision
    suffixes: dict[str, Suffix] | None = Field(default=None, max_length=100)


class EditionCompareBody(_Model):
    """Compare the copies again by the rules, or ask the AI too (EDITION-RENAMES-3)."""

    source: Literal["rules", "ai"] = "rules"


def _review(state: ServerState, review_id: str) -> EditionReview:
    found = AppEditionReviews(state.db).get(review_id)
    if found is None:
        raise not_found(f"edition review {review_id}")
    return found


@router.get("/editions/{review_id}", response_model=EditionReview, responses=ERROR_RESPONSES)
async def get_edition(review_id: str, state: State) -> EditionReview:
    return served(state, _review(state, review_id))


@router.post(
    "/editions/{review_id}/decision",
    status_code=202,
    response_model=JobQueued,
    responses=ERROR_RESPONSES,
)
async def decide_edition(review_id: str, body: EditionDecisionBody, state: State) -> JobQueued:
    """Queue the decision's worker job. Copies outside the review, a decided review and
    one another decision is working on are refused with 409."""
    found = _review(state, review_id)
    unknown = sorted(set(body.suffixes or {}) - {c.copy_id for c in found.copies})
    if unknown:
        raise ApiError(409, "not_offered", f"not a copy of this review: {', '.join(unknown)}")
    try:
        job_id = await review_jobs.decide_edition(
            state.supervisor, review_id, body.decision, body.suffixes, by=DECIDER
        )
    except KeyError:
        raise not_found(f"edition review {review_id}") from None
    except EditionResolvedError as exc:
        raise ApiError(409, "already_resolved", str(exc)) from None
    except EditionBusyError as exc:
        raise ApiError(409, "busy", str(exc)) from None
    except ValueError as exc:
        raise ApiError(409, "not_waiting", str(exc)) from None
    return JobQueued(job_id=job_id)


@router.post(
    "/editions/{review_id}/compare",
    status_code=202,
    response_model=JobQueued,
    responses=ERROR_RESPONSES,
)
async def compare_edition(review_id: str, body: EditionCompareBody, state: State) -> JobQueued:
    """Queue Compare again or Ask AI; the new verdict lands on the review."""
    _review(state, review_id)
    try:
        job_id = await review_jobs.compare_edition(state.supervisor, review_id, body.source)
    except KeyError:
        raise not_found(f"edition review {review_id}") from None
    except EditionResolvedError as exc:
        raise ApiError(409, "already_resolved", str(exc)) from None
    return JobQueued(job_id=job_id)
