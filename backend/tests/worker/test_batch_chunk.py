"""F-BATCH-STEPS in the worker: a ``batch`` job runs one chunk across runs and resumes
them (BATCH-STEPS-7, -9, -15, -19)."""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any

import pytest

from rifferr.api.batch_scheduler import BatchScheduler
from rifferr.appdb import AppLanes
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


async def test_BATCH_STEPS_16_cancel_queued_run_between_chunks_clears_parked_lanes(
    h: Harness,
) -> None:
    """Cancelling a multi-album run while queued after chunk 1 must cancel its remaining
    parked lanes so chunk 2 does not run them."""
    source = wf("{id: rg, uses: test.batch, batch: {chunk: 1}}", SEEN)
    await parked(h, RUNS[0], source, "A", "B")
    # Run chunk 1 (album A); album B remains parked while RUNS[0] is requeued.
    batch_job(h)
    await h.until(lambda: len(BatchSeenStep.calls) == 1)
    # Wait until RUNS[0] finishes its resume of album A and goes back to waiting_batch,
    # then requeue it explicitly to simulate cancelling while queued between chunks.
    await h.until(lambda: state(h, RUNS[0]) == "waiting_batch")
    assert h.db.requeue(RUNS[0])
    assert state(h, RUNS[0]) == "queued"
    await h.supervisor.cancel(RUNS[0])
    assert state(h, RUNS[0]) == "cancelled"
    assert AppParks(h.db).batches("main") == []
    assert AppParks(h.db).parked("main", "t", "rg") == []
    # Every lane of the cancelled run is final (cancelled or done).
    lanes = AppLanes(h.db).load(RUNS[0])
    assert all(ln.final for ln in lanes.values())


async def test_BATCH_STEPS_16_cancel_run_during_running_chunk_does_not_overwrite_lanes(
    h: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Cancelling a run while a batch chunk is running must not let _finish_pass
    overwrite its cancelled lanes or emit events after run.finished."""
    import asyncio

    source = wf("{id: rg, uses: test.batch, batch: {}}", SEEN)
    await parked(h, RUNS[0], source, "A")
    await parked(h, RUNS[1], source, "B")

    entered = asyncio.Event()
    release = asyncio.Event()
    orig_run = BatchSeenStep.run

    async def slow_run(self: BatchSeenStep, ctx: Any) -> Any:
        entered.set()
        await release.wait()
        return await orig_run(self, ctx)

    monkeypatch.setattr(BatchSeenStep, "run", slow_run)
    job_id = batch_job(h)
    await asyncio.wait_for(entered.wait(), timeout=5)
    # Cancel RUNS[0] while the batch chunk is actively executing.
    await h.supervisor.cancel(RUNS[0])
    assert state(h, RUNS[0]) == "cancelled"
    release.set()
    await h.until(lambda: (j := h.db.job(job_id)) is not None and j.state == "succeeded")
    await h.until(lambda: state(h, RUNS[1]) == "succeeded")
    assert state(h, RUNS[0]) == "cancelled"
    lanes_0 = AppLanes(h.db).load(RUNS[0])
    assert all(ln.state == "cancelled" for ln in lanes_0.values())
    events_0 = [e.type for e in h.db.events_since(RUNS[0], 0)]
    assert events_0[-1] == "run.finished"


async def test_BATCH_STEPS_10_run_now_excludes_later_arrivals_while_review_active(
    h: Harness,
) -> None:
    """When Run now queues a batch while review is active (only_run_now=True), a later
    arrival B must stay parked even when space remains in the chunk."""
    source = wf("{id: rg, uses: test.batch, batch: {chunk: 5}}", SEEN)
    await parked(h, RUNS[0], source, "A")
    lane_a = next(iter(AppLanes(h.db).load(RUNS[0])))
    await parked(h, RUNS[1], source, "B")
    job_id = batch_job(h, run_now=[f"{RUNS[0]}/{lane_a}"], only_run_now=True)
    await h.until(lambda: (j := h.db.job(job_id)) is not None and j.state == "succeeded")
    await h.until(lambda: state(h, RUNS[0]) == "succeeded")
    assert state(h, RUNS[1]) == "waiting_batch"
    assert [c.run_ids for c in BatchSeenStep.calls] == [(RUNS[0],)]
    assert len(AppParks(h.db).parked("main", "t", "rg")) == 1


async def test_BATCH_STEPS_10_run_now_cancelling_covered_lane_leaves_later_arrival_parked(
    h: Harness,
) -> None:
    """If the only Run now lane A is cancelled before claim, later arrival B stays parked."""
    source = wf("{id: rg, uses: test.batch, batch: {chunk: 5}}", SEEN)
    await parked(h, RUNS[0], source, "A")
    lane_a = next(iter(AppLanes(h.db).load(RUNS[0])))
    await parked(h, RUNS[1], source, "B")
    await h.supervisor.cancel(RUNS[0])
    job_id = batch_job(h, run_now=[f"{RUNS[0]}/{lane_a}"], only_run_now=True)
    await h.until(lambda: (j := h.db.job(job_id)) is not None and j.state == "succeeded")
    done = h.db.job(job_id)
    assert done is not None
    assert done.result == {"albums": 0}
    assert state(h, RUNS[1]) == "waiting_batch"
    assert BatchSeenStep.calls == []
    assert len(AppParks(h.db).parked("main", "t", "rg")) == 1


async def test_BATCH_STEPS_7_called_workflow_batch_uses_child_chunk_size(h: Harness) -> None:
    """A batch job for a step inside a called workflow must expand stored_calls to read
    the child step's chunk size (not fall back to the default)."""
    from rifferr.engine import StepTypeRegistry
    from rifferr.steps.workflow_call import WorkflowCallStep

    h.worker.registry = StepTypeRegistry([*h.worker.registry._types.values(), WorkflowCallStep()])
    parent_src = (
        "name: parent\n"
        "steps:\n"
        "  - {id: sub, uses: workflow, with: {workflow: child.yaml}}\n"
        "  - {id: seen, uses: test.seen}\n"
    )
    child_src = "name: child\nsteps:\n  - {id: rg, uses: test.batch, batch: {chunk: 2}}\n"
    for run_id, names in ((RUNS[0], ("A", "B")), (RUNS[1], ("C",))):
        for name in names:
            h.backend.add_album({"album": name, RUN_MARKER: run_id, "items": [{"title": "t"}]})
        payload: dict[str, Any] = {
            "source": parent_src,
            "source_name": "parent.yaml",
            "vars": {},
            "trusted": True,
            "called": [{"path": "child.yaml", "source": child_src, "sha256": "0" * 64}],
        }
        h.db.submit("main", payload, workflow="parent", run_id=run_id)
        h.queue.put_nowait(WorkerCommand(kind="start_run", profile="main"))
        await h.until(lambda r=run_id: state(h, r) == "waiting_batch")
    job_id = batch_job(h)
    await h.until(lambda: (j := h.db.job(job_id)) is not None and j.state == "succeeded")
    done = h.db.job(job_id)
    assert done is not None
    assert done.result == {"albums": 2}
    assert state(h, RUNS[1]) == "waiting_batch"
