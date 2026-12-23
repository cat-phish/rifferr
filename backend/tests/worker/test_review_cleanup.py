# ruff: noqa: F811
"""Individual decisions and failed reviews during edition moves."""

from typing import Literal, cast
from unittest.mock import Mock

import pytest

from rifferr.api.models import RunDecision
from rifferr.api.routes.review import decide_run
from rifferr.api.state import ServerState
from rifferr.appdb import AppChangeSets, AppLanes, AppMoveConflicts
from rifferr.appdb_editions import AppEditionReviews
from tests.worker.test_edition_moves import album, folder
from tests.worker.test_edition_reviews import EDITIONS, EditionHarness, h  # noqa: F401
from tests.worker.test_gates import RUN


@pytest.mark.parametrize("decision", ["accept", "reject"])
async def test_REVIEW_QUEUE_7_bulk_skips_library_renames(
    h: EditionHarness, decision: Literal["accept", "reject"]
) -> None:
    album(h, "Grace", "/inbox/Grace", run=True)
    old = album(h, "Grace", "/music/GBH/Grace")
    ordinary = album(h, "Other", "/inbox/Other", run=True)
    await h.waiting_review()
    assert await h.decide("apply", {old: " (1994)"}) == "succeeded"
    changes = AppChangeSets(h.db)
    await h.until(lambda: h.state() == "waiting_review" and len(changes.waiting(run_id=RUN)) == 2)
    jobs = await decide_run(RUN, RunDecision(decision=decision), cast(ServerState, h))
    (job,) = jobs.job_ids
    assert await h.job_done(job) == "succeeded"
    (pending,) = changes.waiting(run_id=RUN)
    assert pending.changeset.library_renames()
    assert h.title(old) == "Grace"
    assert folder(h, ordinary) == ("/music/GBH/Other" if decision == "accept" else "/inbox/Other")


async def test_EDITION_RENAMES_7_failed_retry_retires_proposal(h: EditionHarness) -> None:
    new = album(h, "Grace", "/inbox/Grace", run=True)
    old = album(h, "Grace", "/music/GBH/Old")
    taken = "/music/GBH/Grace/1 t.flac"
    h.backend.add_files({taken: "stray"})
    await h.waiting_review()
    assert await h.decide("apply", {old: " (1994)"}) == "succeeded"
    moves = AppMoveConflicts(h.db)
    await h.until(lambda: h.state() == "waiting_review" and bool(moves.pending(run_id=RUN)))
    (conflict,) = moves.pending(run_id=RUN)
    del h.backend.fs[taken]
    h.backend.fail_files["/music/GBH/Old/1 t.flac"] = "disk full"
    job = await h.supervisor.decide_move(conflict.id, "retry", by="ui")
    assert job is not None
    assert await h.job_done(job) == "failed"
    h.backend.fail_files.clear()
    failed = next(
        s.changeset for s in AppChangeSets(h.db).for_run(RUN) if s.changeset.library_renames()
    )
    with pytest.raises(ValueError, match="already rejected"):
        await h.supervisor.decide(failed.id, accept=True)
    assert h.title(old) == "Grace"
    job = await h.supervisor.decide_move(conflict.id, "retry", by="ui")
    assert job is not None
    assert await h.job_done(job) == "succeeded"
    await h.until(lambda: h.state() == "succeeded")
    assert folder(h, new) == "/music/GBH/Grace"
    assert h.title(old) == "Grace (1994)"


@pytest.mark.parametrize("storage", [False, True])
async def test_EDITION_RENAMES_2_review_error_blocks_only_matching_lane(
    h: EditionHarness, monkeypatch: pytest.MonkeyPatch, storage: bool
) -> None:
    new = album(h, "Grace", "/inbox/Grace", run=True)
    old = album(h, "Grace", "/music/GBH/Grace")
    alone = album(h, "Other", "/inbox/Other", run=True)
    fault = Mock(side_effect=OSError("read failed"))
    if storage:
        monkeypatch.setattr(AppEditionReviews, "add", fault)
    else:
        monkeypatch.setattr(h.backend, "edition_facts", fault)
    h.submit(
        EDITIONS.replace("uses: library.editions", "uses: library.editions, on_error: continue")
    )
    await h.until(lambda: h.state() == "waiting_review")
    lanes = AppLanes(h.db).load(RUN)
    assert lanes[alone].steps["after"] == "succeeded"
    assert "after" not in lanes[new].steps
    if storage:
        assert lanes[new].state == "failed"
    else:
        review = h.review()
        assert review.verdict.error == "OSError: read failed"
        assert [c.copy_id for c in review.copies] == [new, old]
