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
from typing import Any

from pydantic import JsonValue
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from rifferr.appdb import AppDB, Job
from rifferr.appdb_batch import AppParks
from rifferr.core.ids import new_ulid
from rifferr.core.workflow import load_workflow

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
        if self.db.jobs(profile, "queued") or any(
            j.kind == "batch" for j in self.db.jobs(profile, "running")
        ):
            return None
        reviewing = bool(self.db.jobs(profile, "waiting_review"))
        idle = self._clock() - self.last_change.get(profile, self.started)
        ready: list[tuple[int, int, dict[str, JsonValue]]] = []
        for order, (workflow, step_id, group) in enumerate(self.parks.batches(profile)):
            parked = self.parks.parked(profile, workflow, step_id, group)
            last = self.parks.last_job(profile, workflow, step_id, group)
            covered = _run_now(last) & {f"{p.run_id}/{p.key}" for p in parked}
            if reviewing and not covered and idle < self._idle_after(parked[0].run_id, step_id):
                continue
            lanes: list[JsonValue] = [*sorted(covered)]
            payload: dict[str, JsonValue] = {
                "workflow": workflow,
                "step_id": step_id,
                "params_hash": group,
                "batch_id": new_ulid(),
                "run_now": lanes,
            }
            if last is not None and last.state == "succeeded" and _continues(last, parked):
                payload["batch_id"] = last.payload.get("batch_id")
                payload["chunk"] = int(str(last.payload.get("chunk", 1))) + 1
            index = self.db.step_index(parked[0].run_id, step_id)
            ready.append((index, order, payload))
        if not ready:
            return None
        index, _, payload = min(ready, key=lambda r: (r[0], r[1]))  # -11: earliest step
        return self.db.submit_job(profile, "batch", payload, None, index)

    def _idle_after(self, run_id: str, step_id: str) -> float:
        job = self.db.job_for_run(run_id)
        try:
            workflow, _ = load_workflow(str(job.payload.get("source", "")) if job else "", "wf")
        except Exception:
            return DEFAULT_IDLE
        spec = next((s for s in workflow.steps if s.id == step_id), None)
        return float(spec.batch.idle_seconds) if spec and spec.batch else DEFAULT_IDLE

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


def _run_now(job: Job | None) -> set[str]:
    lanes: Any = job.payload.get("run_now") if job is not None else None
    return {str(x) for x in lanes} if isinstance(lanes, list) else set()


def _continues(last: Job, parked: list[Any]) -> bool:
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
        mark, status = scheduler.parks.job_mark(), 500

        async def watch(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = int(message["status"])
            await send(message)

        await self.app(scope, receive, watch)
        if status < 400:
            for profile in scheduler.parks.profiles_since(mark):
                scheduler.changed(profile)
