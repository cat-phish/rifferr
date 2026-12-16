"""F-BATCH-STEPS in the worker: a ``batch`` job runs one chunk across runs and resumes
them (BATCH-STEPS-7, -9, -15, -19)."""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any

import pytest

from rifferr.api.batch_scheduler import BatchScheduler
from rifferr.appdb_batch import AppParks
from rifferr.backends.base import RUN_MARKER
from rifferr.engine.events import profile_stream
from rifferr.worker.protocol import WorkerCommand
from tests.conftest import wf
from tests.engine.steps import BatchSeenStep
from tests.worker.test_gates import Harness, serving

RUNS = ("01RUNBATCH0000000000000001", "01RUNBATCH0000000000000002")
SEEN = "{id: seen, uses: test.seen}"


@pytest.fixture
async def h(tmp_path: Path) -> AsyncIterator[Harness]:
    harness = Harness(tmp_path)
    async with serving(harness):
        yield harness
    harness.db.close()


@pytest.fixture(autouse=True)
def _calls() -> Iterator[None]:
    BatchSeenStep.calls.clear()
    yield
    BatchSeenStep.calls.clear()


def state(h: Harness, run_id: str) -> str:
    job = h.db.job_for_run(run_id)
    assert job is not None
    return job.state


async def parked(h: Harness, run_id: str, source: str, *names: str) -> None:
    for name in names:
        h.backend.add_album({"album": name, RUN_MARKER: run_id, "items": [{"title": "t"}]})
    payload: dict[str, Any] = {
        "source": source,
        "source_name": "wf.yaml",
        "vars": {},
        "trusted": True,
    }
    h.db.submit("main", payload, run_id=run_id)
    h.queue.put_nowait(WorkerCommand(kind="start_run", profile="main"))
    await h.until(lambda: state(h, run_id) == "waiting_batch")


def batch_job(h: Harness, **extra: Any) -> str:
    ((workflow, step_id, params_hash),) = AppParks(h.db).batches("main")
    payload: dict[str, Any] = {
        "workflow": workflow,
        "step_id": step_id,
        "params_hash": params_hash,
        "batch_id": "01BATCH",
        **extra,
    }
    job = h.db.submit_job("main", "batch", payload, None)
    h.queue.put_nowait(WorkerCommand(kind="start_run", profile="main"))
    return job.id


async def test_BATCH_STEPS_9_a_batch_job_runs_one_chunk_and_resumes_its_runs(
    h: Harness,
) -> None:
    source = wf("{id: rg, uses: test.batch, batch: {}}", SEEN)
    await parked(h, RUNS[0], source, "A", "B")
    await parked(h, RUNS[1], source, "C")
    job = batch_job(h)
    await h.until(lambda: all(state(h, r) == "succeeded" for r in RUNS))
    (call,) = BatchSeenStep.calls
    assert call.run_ids == RUNS
    done = h.db.job(job)
    assert done is not None
    assert done.state == "succeeded"
    assert done.result == {"albums": 3}
    seen = [e.data["line"] for e in h.db.events_since(RUNS[0], 0) if e.type == "run.step.log"]
    assert "seen: A,B" in seen
    assert AppParks(h.db).batches("main") == []


async def test_BATCH_STEPS_7_chunks_are_oldest_first(h: Harness) -> None:
    source = wf("{id: rg, uses: test.batch, batch: {chunk: 2}}", SEEN)
    await parked(h, RUNS[0], source, "A", "B")
    await parked(h, RUNS[1], source, "C")
    batch_job(h)
    await h.until(lambda: state(h, RUNS[0]) == "succeeded")
    # The start rule queues the next chunk of the same batch (-9).
    scheduler = BatchScheduler(h.db, h.supervisor.wake)
    assert len(await scheduler.tick()) == 1
    await h.until(lambda: state(h, RUNS[1]) == "succeeded")
    assert [c.run_ids for c in BatchSeenStep.calls] == [(RUNS[0],), (RUNS[1],)]
    finished = [
        e.data["batch"]
        for r in RUNS
        for e in h.db.events_since(r, 0)
        if e.type == "run.step.finished" and e.step_id == "rg"
    ]
    assert [(b["id"], b["chunk"]) for b in finished] == [("01BATCH", 1), ("01BATCH", 2)]  # type: ignore[index, call-overload]


async def test_BATCH_STEPS_7_without_run_now_only_one_chunk_runs(h: Harness) -> None:
    source = wf("{id: rg, uses: test.batch, batch: {chunk: 2}}", SEEN)
    await parked(h, RUNS[0], source, "A", "B")
    await parked(h, RUNS[1], source, "C")
    batch_job(h)
    await h.until(lambda: state(h, RUNS[0]) == "succeeded")
    assert state(h, RUNS[1]) == "waiting_batch"
    assert len(BatchSeenStep.calls) == 1


async def test_BATCH_STEPS_19_batch_events_on_the_profile_stream(h: Harness) -> None:
    source = wf("{id: rg, uses: test.batch, batch: {chunk: 2}}", SEEN)
    await parked(h, RUNS[0], source, "A", "B")
    await parked(h, RUNS[1], source, "C")
    batch_job(h)
    await h.until(lambda: state(h, RUNS[0]) == "succeeded")
    await BatchScheduler(h.db, h.supervisor.wake).tick()
    await h.until(lambda: state(h, RUNS[1]) == "succeeded")
    events = [
        (e.type, e.data)
        for e in h.db.events_since(profile_stream("main"), 0)
        if e.type.startswith("batch.")
    ]
    base = {"profile": "main", "workflow": "t", "step_id": "rg", "batch_id": "01BATCH"}
    assert events == [
        ("batch.started", {**base, "chunks": 2, "albums": 3}),
        ("batch.chunk.finished", {**base, "chunk": 1, "failed": []}),
        ("batch.chunk.finished", {**base, "chunk": 2, "failed": []}),
        ("batch.finished", {**base, "albums": 3}),
    ]
