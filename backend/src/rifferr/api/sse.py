"""Server-Sent Events (API-8, API-9). The UI never polls."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator

from rifferr.api.state import ServerState
from rifferr.engine import Event

STREAM_HEADERS = {"cache-control": "no-cache", "x-accel-buffering": "no"}
BACKFILL_BATCH = 500


def format_event(event: Event) -> str:
    return f"id: {event.seq}\nevent: {event.type}\ndata: {event.model_dump_json()}\n\n"


def _superseded(state: ServerState, run_id: str, seq: int) -> bool:
    """Whether a retry or reopen restarted the run after the ``run.finished`` at ``seq``."""
    restarted = ("run.lane.retried", "run.resumed", "run.finished")
    if state.db.events_since(run_id, seq, restarted, limit=1):
        return True
    job = state.db.job_for_run(run_id)
    # A reopened job is queued, then running, before any event says so. A finished run is
    # neither: the job row is updated before its run.finished is stored.
    return job is not None and job.state in ("queued", "running")


async def run_events(state: ServerState, run_id: str, after: int) -> AsyncGenerator[str]:
    """Replay persisted events after ``after``, then live ones; end after run.finished.

    A superseded run.finished is left out: clients close their stream when they get one."""
    queue = state.hub.subscribe(run_id)  # before replay, so nothing slips between the two
    try:
        last = after
        while not state.hub.closed:
            batch = state.db.events_since(run_id, last, limit=BACKFILL_BATCH)
            if not batch:
                break
            for event in batch:
                last = event.seq
                if event.type == "run.finished" and _superseded(state, run_id, event.seq):
                    continue
                yield format_event(event)
                if event.type == "run.finished":
                    return
            if len(batch) < BACKFILL_BATCH:
                break
            await asyncio.sleep(0)
        while True:
            try:
                event = await state.hub.next(queue, state.keepalive)
            except TimeoutError:
                yield ": keepalive\n\n"
                continue
            if event is None:  # the server is shutting down
                return
            if event.seq <= last:
                continue
            yield format_event(event)
            last = event.seq
            if event.type == "run.finished":
                return
    finally:
        state.hub.unsubscribe(queue)


async def all_run_events(state: ServerState) -> AsyncGenerator[str]:
    """Run-level, review-level and ``changeset.*`` events of every run, live only
    (API-9, REVIEW-QUEUE-10)."""
    queue = state.hub.subscribe(None)
    try:
        yield ": connected\n\n"
        while True:
            try:
                event = await state.hub.next(queue, state.keepalive)
            except TimeoutError:
                yield ": keepalive\n\n"
                continue
            if event is None:  # the server is shutting down
                return
            yield f"event: {event.type}\ndata: {event.model_dump_json()}\n\n"
    finally:
        state.hub.unsubscribe(queue)
