"""Queueing Edition review decisions and comparisons (F-EDITION-RENAMES Interfaces).

The API calls these with the server's supervisor. A decision claims the review, is logged
(UNDO-STEP-6) and runs as a worker job, as the other interactive review kinds do. Kept
out of ``supervisor.py`` to keep that file's size in check.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING

from pydantic import JsonValue

from rifferr.appdb_editions import AppEditionReviews, EditionResolvedError
from rifferr.core.edition_reviews import EditionDecision, EditionReview

if TYPE_CHECKING:
    from rifferr.worker.supervisor import WorkerSupervisor as Supervisor


def _open(sup: Supervisor, review_id: str) -> tuple[AppEditionReviews, EditionReview]:
    if sup._shutting_down:  # pyright: ignore[reportPrivateUsage]
        raise RuntimeError("server is shutting down")
    store = AppEditionReviews(sup.db)
    found = store.get(review_id)
    if found is None:
        raise KeyError(review_id)
    return store, found


async def decide_edition(
    sup: Supervisor,
    review_id: str,
    decision: EditionDecision,
    suffixes: Mapping[str, str] | None,
    *,
    by: str | None = None,
) -> str:
    """Queue Apply renames, Keep names or Fail album and return the job id. Raises
    ``KeyError`` (unknown), ``EditionResolvedError`` (decided), ``EditionBusyError``
    (another decision is running) or ``ValueError`` while its run isn't waiting."""
    store, found = _open(sup, review_id)
    job = sup.db.job_for_run(found.run_id)
    if found.state == "pending" and (job is None or job.state != "waiting_review"):
        state = job.state if job is not None else "missing"
        raise ValueError(f"run {found.run_id} is {state}; the review can't be decided yet")
    claimed = store.claim(review_id, "pending-job")
    sup._log_decision(  # pyright: ignore[reportPrivateUsage]
        "edition",
        claimed.profile,
        claimed.run_id,
        [claimed.album_id],
        claimed.step_id,
        f"Edition: {decision}",
        by,
    )
    payload: dict[str, JsonValue] = {"review_id": review_id, "decision": decision, "by": by}
    payload["suffixes"] = dict(suffixes) if suffixes is not None else None
    queued = sup.db.submit_job(claimed.profile, "edition_decision", payload, claimed.run_id)
    store.set_claim(review_id, queued.id)
    await sup.wake(claimed.profile)
    return queued.id


async def compare_edition(sup: Supervisor, review_id: str, source: str) -> str:
    """Queue Compare again (``rules``) or Ask AI (``ai``) on a pending review. It claims
    nothing: the verdict is advice. Raises ``KeyError`` or ``EditionResolvedError``."""
    _, review = _open(sup, review_id)
    if review.state != "pending":
        raise EditionResolvedError(review_id, review.state)
    payload: dict[str, JsonValue] = {"review_id": review_id, "source": source}
    job = sup.db.submit_job(review.profile, "edition_compare", payload, review.run_id)
    await sup.wake(review.profile)
    return job.id
