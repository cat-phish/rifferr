"""When a batch starts on its own (F-BATCH-STEPS BATCH-STEPS-8, -9, -11).

For each profile with parked albums, the server queues a ``batch`` job when:

- the profile has no queued jobs and no batch job running (-11: one at a time), and
- the review queue is empty (no run waits for review), or no change was made on the
  profile for the step's ``idle_after``, or Run now covered some of the parked albums
  (-10).

A **change** is a successful mutating API request that queued a job for the profile
(review decisions, picks, edits, undo, reopen, send-back, retries all do). The time of
the last change is kept in memory only; after a server start it counts from the start.
With several batch steps ready, the one earliest in its workflow starts first.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from pydantic import JsonValue
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from rifferr.api.pipeline_models import BatchChunk, PipelineBatch
from rifferr.appdb import AppDB, Job
from rifferr.appdb_batch import AppParks
from rifferr.change_tracker import track_profile_changes
from rifferr.core.ids import new_ulid
from rifferr.core.workflow import expand, load_workflow
from rifferr.core.workflow.models import BatchSpec, Workflow
from rifferr.engine.batch import Parked, chunk_size
from rifferr.workflow_calls import stored_calls

log = logging.getLogger(__name__)

DEFAULT_IDLE = 300.0
TICK = 2.0
"""Seconds between checks of the start rule."""


class BatchScheduler:
    """Checks the start rule per profile and queues ``batch`` jobs."""

    def __init__(
        self,
        db: AppDB,
        wake: Callable[[str], Awaitable[None]],
        *,
        clock: Callable[[], float] = time.monotonic,
        interval: float = TICK,
    ) -> None:
        self.db = db
        self.parks = AppParks(db)
        self._wake = wake
        self._clock = clock
        self.interval = interval
        self.started = clock()
        self.last_change: dict[str, float] = {}
        self._task: asyncio.Task[None] | None = None

    def changed(self, profile: str) -> None:
        self.last_change[profile] = self._clock()

    async def tick(self) -> list[str]:
        """Check every profile with parked albums; returns the ids of jobs queued."""
        queued: list[str] = []
        for profile in self.parks.profiles():
            job = self.start(profile)
            if job is not None:
                queued.append(job.id)
                await self._wake(profile)
        return queued

    def start(self, profile: str) -> Job | None:
        """Queue the next batch job of ``profile`` if the start rule holds."""
        if self._busy(profile) is not None:
            return None
        ready = [w for w in self._waiting(profile) if w.wait <= 0]
        if not ready:
            return None
        w = min(ready, key=lambda w: w.index)  # -11: earliest step; stable, so oldest group
        lanes: list[JsonValue] = [*sorted(w.covered)]
        payload: dict[str, JsonValue] = {
            "workflow": w.workflow,
            "step_id": w.step_id,
            "params_hash": w.group,
            "batch_id": new_ulid(),
            "run_now": lanes,
        }
        if w.only_run_now:
            payload["only_run_now"] = True
        last = w.last
        if last is not None and last.state == "succeeded" and _continues(last, w.parked):
            payload["batch_id"] = last.payload.get("batch_id")
            payload["chunk"] = int(str(last.payload.get("chunk", 1))) + 1
            ran = last.result.get("albums", 0) if isinstance(last.result, dict) else 0
            payload["done"] = int(str(last.payload.get("done", 0))) + int(str(ran))
        return self.db.submit_job(profile, "batch", payload, None, w.index)

    def status(self, profile: str, workflow: str | None = None) -> list[PipelineBatch]:
        """BATCH-STEPS-18: each batch step of ``profile`` with parked albums, and why it
        hasn't started."""
        busy = self._busy(profile)
        out: dict[tuple[str, str], PipelineBatch] = {}
        for w in self._waiting(profile):
            if workflow is not None and w.workflow != workflow:
                continue
            key = (w.workflow, w.step_id)
            b = out.get(key) or PipelineBatch(
                workflow=w.workflow,
                step_id=w.step_id,
                albums=0,
                runs=0,
                idle_after=w.spec.idle_after if w.spec else "5m",
                running=False,
                blocked_by="none",
            )
            runs = {p.run_id for p in w.parked}
            b.albums += len(w.parked)
            b.runs += len(runs)
            job = w.last
            if job is not None and job.state == "running":
                n = int(str(job.payload.get("chunk", 1)))
                size = w.size
                b.running = True
                b.chunk = BatchChunk(n=n, of=max(n, n - 1 + -(-len(w.parked) // size)))
            elif busy is not None and not b.running:
                b.blocked_by = busy
            elif w.wait > 0 and not b.running:
                b.blocked_by = "review_active"
                b.starts_at = datetime.now(UTC) + timedelta(seconds=w.wait)
            out[key] = b
        for b in out.values():
            if b.running:
                b.blocked_by, b.starts_at = "none", None
        return list(out.values())

    def _busy(self, profile: str) -> Literal["jobs_queued"] | None:
        """Jobs go first, and one batch runs at a time (-8, -11)."""
        if self.db.jobs(profile, "queued") or any(
            j.kind == "batch" for j in self.db.jobs(profile, "running")
        ):
            return "jobs_queued"
        return None

    def _waiting(self, profile: str) -> list[_Waiting]:
        """Each group of parked albums, earliest step first, with how long it still waits
        (0 or less: it may start)."""
        reviewing = bool(self.db.jobs(profile, "waiting_review"))
        idle = self._clock() - self.last_change.get(profile, self.started)
        found: list[_Waiting] = []
        for workflow, step_id, group in self.parks.batches(profile):
            parked = self.parks.parked(profile, workflow, step_id, group)
            last = self.parks.last_job(profile, workflow, step_id, group)
            covered = _run_now(last) & {f"{p.run_id}/{p.key}" for p in parked}
            wf = self._workflow(parked[0].run_id)
            spec = next((s for s in wf.steps if s.id == step_id), None) if wf else None
            batch = spec.batch if spec else None
            idle_after = float(batch.idle_seconds) if batch else DEFAULT_IDLE
            normal_wait = idle_after - idle if reviewing else 0.0
            wait = 0.0 if covered else normal_wait
            size = chunk_size(wf, step_id) if wf else 1
            index = self.db.step_index(parked[0].run_id, step_id)
            found.append(
                _Waiting(
                    workflow,
                    step_id,
                    group,
                    parked,
                    last,
                    covered,
                    batch,
                    wait,
                    size,
                    index,
                    normal_wait > 0,
                )
            )
        return sorted(found, key=lambda w: w.index)

    def only_run_now(self, profile: str, workflow: str, step_id: str, group: str) -> bool:
        """Whether the normal start rule is still blocked for this batch group (BATCH-STEPS-10)."""
        for w in self._waiting(profile):
            if (w.workflow, w.step_id, w.group) == (workflow, step_id, group):
                return w.only_run_now
        return False

    def _workflow(self, run_id: str) -> Workflow | None:
        job = self.db.job_for_run(run_id)
        if job is None:
            return None
        try:
            wf, doc = load_workflow(str(job.payload.get("source", "")), "wf")
            return expand(wf, stored_calls(wf, doc, job.payload))
        except Exception:
            return None

    def start_loop(self) -> None:
        self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task

    async def _loop(self) -> None:
        while True:
            try:
                await self.tick()
            except Exception:  # never let the scheduler die
                log.exception("checking batch steps failed")
            await asyncio.sleep(self.interval)


@dataclass
class _Waiting:
    workflow: str
    step_id: str
    group: str
    parked: list[Parked]
    last: Job | None
    covered: set[str]
    spec: BatchSpec | None
    wait: float
    size: int
    index: int
    only_run_now: bool = False


def _run_now(job: Job | None) -> set[str]:
    lanes: Any = job.payload.get("run_now") if job is not None else None
    return {str(x) for x in lanes} if isinstance(lanes, list) else set()


def _continues(last: Job, parked: list[Parked]) -> bool:
    """Albums parked before the last chunk started are left over from its batch."""
    return last.claimed_at is not None and any(p.parked_at < last.claimed_at for p in parked)


class ChangeTracker:
    """ASGI middleware: a successful mutating request that queued jobs is a change on
    their profiles (BATCH-STEPS-8). GET requests never count."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["method"] in ("GET", "HEAD", "OPTIONS"):
            await self.app(scope, receive, send)
            return
        state = getattr(scope["app"].state, "rifferr", None)
        scheduler: BatchScheduler | None = getattr(state, "batches", None)
        if scheduler is None:
            await self.app(scope, receive, send)
            return
        status = 500

        async def watch(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = int(message["status"])
            await send(message)

        with track_profile_changes() as touched:
            await self.app(scope, receive, watch)
        if status < 400:
            for profile in touched:
                scheduler.changed(profile)
