"""F-BATCH-STEPS BATCH-STEPS-10, -11: Run now (``POST /api/pipeline/batch``)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from rifferr.appdb import AppDB, AppLanes
from rifferr.appdb_batch import AppParks
from rifferr.engine.batch import Parked
from rifferr.engine.lanes import Hold, Lane
from tests.api.conftest import Api, post

T0 = datetime(2026, 12, 16, 12, 0, tzinfo=UTC)
WF = "name: tagging\nsteps:\n  - {id: rg, uses: shell, batch: {}, with: {run: [ls]}}\n"


@pytest.fixture(autouse=True)
def _no_worker(api: Api, monkeypatch: pytest.MonkeyPatch) -> None:
    async def wake(profile: str) -> None:
        return None

    monkeypatch.setattr(api.state.supervisor, "wake", wake)


def park(db: AppDB, key: str, minutes: int = 0) -> str:
    """A run of ``tagging`` with album ``key`` parked at ``rg``."""
    job = db.submit("main", {"source": WF, "vars": {}}, workflow="tagging")
    while (claimed := db.claim_next("main")) is not None and claimed.run_id != job.run:
        pass  # a queued batch job is claimed first: it then counts as running
    lane = Lane(key, f"Band - {key}", "waiting", "rg", [Hold("batch", "tagging:rg")])
    AppLanes(db).save(job.run, [lane])
    assert db.suspend(job.run, "p", [], [], "waiting_batch")
    when = T0 + timedelta(minutes=minutes)
    AppParks(db).park([Parked(job.run, key, "main", "tagging", "rg", {}, "", when)])
    return job.run


BODY = {"profile": "main", "workflow": "tagging", "step_id": "rg"}


async def test_BATCH_STEPS_10_run_now_queues_a_batch_job(api: Api) -> None:
    run = park(api.state.db, "a1")
    r = await post(api, "/api/pipeline/batch", BODY)
    assert r.status_code == 202, r.text
    job = api.state.db.job(r.json()["job_id"])
    assert job is not None
    assert job.kind == "batch"
    assert job.state == "queued"
    assert job.payload["run_now"] == [f"{run}/a1"]
    assert (job.payload["workflow"], job.payload["step_id"]) == ("tagging", "rg")


async def test_BATCH_STEPS_10_pressing_again_adds_albums_to_the_same_job(api: Api) -> None:
    first = park(api.state.db, "a1")
    r = await post(api, "/api/pipeline/batch", BODY)
    second = park(api.state.db, "a2", minutes=1)
    again = await post(api, "/api/pipeline/batch", BODY)
    assert again.status_code == 202
    assert again.json()["job_id"] == r.json()["job_id"]  # -11: no second job
    job = api.state.db.job(r.json()["job_id"])
    assert job is not None
    assert job.payload["run_now"] == [f"{first}/a1", f"{second}/a2"]
    batches = [j for j in api.state.db.jobs("main") if j.kind == "batch"]
    assert len(batches) == 1


async def test_BATCH_STEPS_10_nothing_parked_is_409(api: Api) -> None:
    api.add_workflow("tagging", WF)
    r = await post(api, "/api/pipeline/batch", BODY)
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "nothing_parked"


async def test_BATCH_STEPS_10_unknown_step_or_profile_is_404(api: Api) -> None:
    api.add_workflow("tagging", WF)
    r = await post(api, "/api/pipeline/batch", {**BODY, "step_id": "nope"})
    assert r.status_code == 404
    r = await post(api, "/api/pipeline/batch", {**BODY, "profile": "nope"})
    assert r.status_code == 404
