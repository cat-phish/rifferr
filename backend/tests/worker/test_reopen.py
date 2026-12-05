"""F-UNDO-STEP: reopen an album at a step, undoing its changes from there on
(UNDO-STEP-1 .. -3, -6)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path

import pytest

from rifferr.appdb import AppDecisions, AppLanes
from rifferr.core.changeset import ChangeSet, ChangeSource, FieldChange, TargetChange, TargetRef
from rifferr.core.selection import Selection
from rifferr.trust import workflow_hash
from tests.worker.conftest import wf
from tests.worker.test_gates import RUN, Harness, serving

TAG = "{id: tag, uses: test.propose, apply: auto, with: {set: {label: L}}}"
YEAR = "{id: year, uses: test.propose, apply: review, with: {set: {year: 2002}}}"


@pytest.fixture
async def h(tmp_path: Path) -> AsyncIterator[Harness]:
    harness = Harness(tmp_path)
    async with serving(harness):
        yield harness
    harness.db.close()


def year(h: Harness) -> object:
    (album,) = h.backend.query(Selection())
    return album.fields.get("year")


def lane(h: Harness) -> tuple[str, str | None]:
    (only,) = AppLanes(h.db).load(RUN).values()
    return only.state, only.position


def pending(h: Harness) -> list[str]:
    return [c.changeset.id for c in h.changesets.for_run(RUN) if c.state == "proposed"]


async def accepted_run(h: Harness) -> str:
    h.album("A")
    h.submit(wf(TAG, YEAR))
    await h.until(lambda: h.state() == "waiting_review" and len(pending(h)) == 1)
    await h.supervisor.decide(pending(h)[0], accept=True, by="ui")
    await h.until(lambda: h.state() == "succeeded")
    assert h.labels() == {"A": "L"}
    assert year(h) == 2002
    (only,) = AppLanes(h.db).load(RUN)
    return only


async def test_UNDO_STEP_1_reopen_undoes_from_the_step_on_and_runs_it_again(h: Harness) -> None:
    album = await accepted_run(h)
    await h.supervisor.reopen(RUN, album, "year", ["year"], by="ui")
    await h.until(lambda: h.state() == "waiting_review" and len(pending(h)) == 1)
    assert year(h) == 2001  # the accepted change was undone
    assert h.labels() == {"A": "L"}  # the earlier step's change stays
    assert lane(h)[0] == "waiting"
    assert any("reopened at year" in line for line in h.logs())


async def test_UNDO_STEP_1_start_over_undoes_every_later_step(h: Harness) -> None:
    album = await accepted_run(h)
    await h.supervisor.reopen(RUN, album, "tag", ["tag", "year"], by="ui")
    await h.until(lambda: h.state() == "waiting_review" and len(pending(h)) == 1)
    assert year(h) == 2001
    assert h.labels() == {"A": "L"}  # tag ran again


async def test_UNDO_STEP_1_reopen_a_waiting_album_closes_its_card(h: Harness) -> None:
    h.album("A")
    h.submit(wf(TAG, YEAR))
    await h.until(lambda: h.state() == "waiting_review" and len(pending(h)) == 1)
    first = pending(h)[0]
    (album,) = AppLanes(h.db).load(RUN)
    await h.supervisor.reopen(RUN, album, "tag", ["tag", "year"], by="ui")
    await h.until(lambda: len(pending(h)) == 1 and pending(h)[0] != first)
    old = h.changesets.get(first)
    assert old is not None
    assert old.state == "rejected"
    assert h.state() == "waiting_review"


async def test_UNDO_STEP_2_not_while_the_run_runs(h: Harness) -> None:
    h.album("A")
    h.db.submit("main", {"source": wf(TAG), "source_name": "wf.yaml", "vars": {}}, run_id=RUN)
    with pytest.raises(ValueError, match="queued"):
        await h.supervisor.reopen(RUN, "x", "tag", ["tag"])
    with pytest.raises(KeyError):
        await h.supervisor.reopen("01NORUN0000000000000000000", "x", "tag", ["tag"])


async def test_UNDO_STEP_6_decisions_are_logged_and_marked_when_reopened(h: Harness) -> None:
    album = await accepted_run(h)
    (entry,) = AppDecisions(h.db).latest("main", 10)
    assert (entry.kind, entry.step_id, entry.label, entry.album_ids) == (
        "changeset",
        "year",
        "Accept",
        [album],
    )
    await h.supervisor.reopen(RUN, album, "year", ["year"], decision_id=entry.id)
    await h.until(lambda: len(pending(h)) == 1)
    marked = AppDecisions(h.db).get(entry.id)
    assert marked is not None
    assert marked.reopened_at is not None


async def test_UNDO_STEP_3_conflict_stops_and_leaves_the_album_where_it_was(h: Harness) -> None:
    album = await accepted_run(h)
    (snap,) = h.backend.query(Selection())
    outside = ChangeSet(
        id="outside",
        profile="main",
        source=ChangeSource(kind="manual", name="test"),
        created_at=datetime.now(UTC),
        targets=[
            TargetChange(
                target=TargetRef(scope="album", id=snap.id),
                changes=[FieldChange(field="year", old=2002, new=1999)],
            )
        ],
    )
    assert h.backend.apply(outside).applied
    job = await h.supervisor.reopen(RUN, album, "year", ["year"])
    await h.until(lambda: h.db.job(job).state == "failed")  # type: ignore[union-attr]
    assert year(h) == 1999
    assert lane(h)[0] == "done"
    assert h.state() == "succeeded"


async def test_UNDO_STEP_11_two_albums_of_one_run_both_go_back(h: Harness) -> None:
    h.album("A")
    h.album("B")
    h.submit(wf(TAG, YEAR))
    await h.until(lambda: h.state() == "waiting_review" and len(pending(h)) == 2)
    first = set(pending(h))
    for cs in list(first):
        await h.supervisor.decide(cs, accept=True, by="ui")
    await h.until(lambda: h.state() == "succeeded")
    albums = list(AppLanes(h.db).load(RUN))
    jobs = [await h.supervisor.reopen(RUN, a, "year", ["year"]) for a in albums]
    await h.until(lambda: len(pending(h)) == 2)
    assert all(h.db.job(j).state == "succeeded" for j in jobs)  # type: ignore[union-attr]
    assert not first & set(pending(h))
    assert [a.fields.get("year") for a in h.backend.query(Selection())] == [2001, 2001]


YEAR_2003 = "{id: year, uses: test.propose, apply: review, with: {set: {year: 2003}}}"


async def test_UNDO_STEP_17_a_waiting_run_reopens_with_the_current_workflow(h: Harness) -> None:
    h.album("A")
    h.submit(wf(TAG, YEAR))
    await h.until(lambda: h.state() == "waiting_review" and len(pending(h)) == 1)
    (album,) = AppLanes(h.db).load(RUN)
    new = wf(TAG, YEAR_2003)
    await h.supervisor.reopen(RUN, album, "year", ["year"], by="ui", current=(new, {}))
    await h.until(lambda: h.state() == "waiting_review" and h.events("run.lane.reopened"))
    await h.until(lambda: len(pending(h)) == 1)
    await h.supervisor.decide(pending(h)[0], accept=True, by="ui")
    await h.until(lambda: h.state() == "succeeded")
    assert year(h) == 2003  # the new text's step ran
    job = h.db.job_for_run(RUN)
    assert job is not None
    assert job.payload["source"] == new
    assert job.workflow_hash == workflow_hash(new)
    (reopened,) = h.events("run.lane.reopened")
    assert reopened.data["workflow"] == "current"
    assert reopened.data["new_hash"] == workflow_hash(new)
    assert reopened.data["old_hash"] == workflow_hash(wf(TAG, YEAR))


async def test_UNDO_STEP_17_a_finished_run_reopens_with_the_current_workflow(h: Harness) -> None:
    album = await accepted_run(h)
    new = wf(TAG, YEAR_2003)
    await h.supervisor.reopen(RUN, album, "year", ["year"], by="ui", current=(new, {}))
    await h.until(lambda: h.state() == "waiting_review" and len(pending(h)) == 1)
    await h.supervisor.decide(pending(h)[0], accept=True, by="ui")
    await h.until(lambda: h.state() == "succeeded")
    assert year(h) == 2003
    job = h.db.job_for_run(RUN)
    assert job is not None
    assert job.payload["source"] == new
