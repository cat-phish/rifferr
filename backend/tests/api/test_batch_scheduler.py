"""F-BATCH-STEPS BATCH-STEPS-8, -9, -11: when a batch starts on its own."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from rifferr.api.batch_scheduler import BatchScheduler
from rifferr.appdb import AppDB, AppLanes
from rifferr.appdb_batch import AppParks
from rifferr.engine.batch import Parked
from rifferr.engine.lanes import Hold, Lane
from tests.api.conftest import Api, post

T0 = datetime(2026, 1, 1, tzinfo=UTC)  # before any job here is claimed
WF = (
    "name: tagging\nsteps:\n"
    "  - {id: early, uses: shell, batch: {idle_after: 60s}, with: {run: [ls]}}\n"
    "  - {id: rg, uses: shell, batch: {idle_after: 60s}, with: {run: [ls]}}\n"
)


class Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


def park(db: AppDB, key: str, step: str = "rg", state: str = "waiting_batch") -> str:
    job = db.submit("main", {"source": WF, "vars": {}}, workflow="tagging")
    while (claimed := db.claim_next("main")) is not None and claimed.id != job.id:
        pass
    db.set_step_order(job.run, ["early", "rg"])
    hold = Hold("batch", f"tagging:{step}")
    AppLanes(db).save(job.run, [Lane(key, key, "waiting", step, [hold])])
    assert db.suspend(job.run, step, [], [], state)  # type: ignore[arg-type]
    AppParks(db).park([Parked(job.run, key, "main", "tagging", step, {}, "", T0)])
    return job.run


@pytest.fixture
def db(tmp_path: Path) -> AppDB:
    return AppDB(tmp_path / "app.db")


def scheduler(db: AppDB, clock: Clock) -> BatchScheduler:
    async def wake(profile: str) -> None:
        return None

    return BatchScheduler(db, wake, clock=clock)


def batch_jobs(db: AppDB) -> list[tuple[str, str]]:
    return [(str(j.payload["step_id"]), j.state) for j in db.jobs("main") if j.kind == "batch"]


async def test_BATCH_STEPS_8_empty_review_queue_starts_at_once(db: AppDB) -> None:
    park(db, "a1")
    queued = await scheduler(db, Clock()).tick()
    assert len(queued) == 1
    job = db.job(queued[0])
    assert job is not None
    assert (job.kind, job.payload["step_id"], job.next_step_index) == ("batch", "rg", 1)


async def test_BATCH_STEPS_8_busy_review_queue_waits_idle_after(db: AppDB) -> None:
    park(db, "a1")
    park(db, "r1", state="waiting_review")  # a person is needed: the queue isn't empty
    clock = Clock()
    s = scheduler(db, clock)  # a server start counts as a change
    clock.t += 59
    assert await s.tick() == []
    s.changed("main")
    clock.t += 59
    assert await s.tick() == []
    clock.t += 2
    assert len(await s.tick()) == 1


async def test_BATCH_STEPS_8_queued_jobs_go_first(db: AppDB) -> None:
    park(db, "a1")
    db.submit_job("main", "choice_apply", {}, None)
    assert await scheduler(db, Clock()).tick() == []


async def test_BATCH_STEPS_11_one_batch_at_a_time_earliest_step_first(db: AppDB) -> None:
    park(db, "a1", step="rg")
    park(db, "b1", step="early")
    s = scheduler(db, Clock())
    assert len(await s.tick()) == 1
    assert batch_jobs(db) == [("early", "queued")]
    assert await s.tick() == []  # one is queued
    assert db.claim_next("main") is not None
    assert await s.tick() == []  # one is running


async def test_BATCH_STEPS_9_next_chunk_continues_the_batch(db: AppDB) -> None:
    park(db, "a1")
    s = scheduler(db, Clock())
    (first,) = await s.tick()
    claimed = db.claim_next("main")
    assert claimed is not None
    assert db.finish_job(first, "succeeded")
    (second,) = await s.tick()  # a1 is still parked: it was parked before the chunk
    one, two = db.job(first), db.job(second)
    assert one is not None
    assert two is not None
    assert two.payload["batch_id"] == one.payload["batch_id"]
    assert two.payload["chunk"] == 2


async def test_BATCH_STEPS_8_only_successful_mutating_requests_are_changes(api: Api) -> None:
    batches = api.state.batches
    assert batches is not None
    await api.client.get("/api/runs?profile=main")
    assert batches.last_change == {}
    r = await post(api, "/api/pipeline/batch", {"profile": "main", "workflow": "x", "step_id": "y"})
    assert r.status_code == 404
    assert batches.last_change == {}
    park(api.state.db, "a1")
    r = await post(
        api, "/api/pipeline/batch", {"profile": "main", "workflow": "tagging", "step_id": "rg"}
    )
    assert r.status_code == 202
    assert "main" in batches.last_change


@pytest.fixture(autouse=True)
def _no_loop(monkeypatch: pytest.MonkeyPatch) -> None:
    """The scheduler's own loop stays off; tests call ``tick``."""
    monkeypatch.setattr(BatchScheduler, "start_loop", lambda self: None)
