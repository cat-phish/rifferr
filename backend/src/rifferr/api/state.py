"""Server-side state shared by the routes: app DB, supervisor, step registry, event hub."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated

from fastapi import Depends, Request
from pydantic import JsonValue

from rifferr.ai.service import AIService
from rifferr.api.batch_scheduler import BatchScheduler
from rifferr.api.transcode import Transcodes
from rifferr.appdb import AppDB
from rifferr.covers.service import CoverService
from rifferr.engine import Event, StepTypeRegistry
from rifferr.engine.events import PROFILE_STREAM_PREFIX, profile_stream
from rifferr.notify.service import NotificationService
from rifferr.settings import KeyringStore, SystemKeyring
from rifferr.triggers import TriggerManager
from rifferr.worker.previews import PreviewSupervisor
from rifferr.worker.supervisor import WorkerSupervisor

RUN_LEVEL_EVENTS = frozenset({"run.started", "run.interrupted", "run.finished"})
#: Also on ``/api/events``, so the review queue updates without polling (REVIEW-QUEUE-10).
REVIEW_EVENTS = frozenset(
    {
        "run.waiting_review",
        "run.waiting_batch",  # F-BATCH-STEPS: the run's state shows without polling
        "run.resumed",
        "review.requested",
        "review.resolved",
        "review.decided",
        "import.requested",
        "import.resolved",
        "cleanup.requested",
        "cleanup.resolved",
        "cover.requested",
        "cover.resolved",
        "choice.requested",
        "choice.resolved",
        "move.requested",
        "move.resolved",
        "prune.requested",
        "prune.resolved",
        "job.finished",
    }
)
#: Lane state changes (C-LANES LANES-2) go on ``/api/events`` too.
LANE_EVENTS = frozenset({"lane.started", "lane.waiting", "lane.resumed", "lane.finished"})
#: Step starts and ends (not their logs), so the review queue can say what an album's
#: lane is doing (F-UI-REFRESH UI-REFRESH-14).
STEP_EVENTS = frozenset({"run.step.started", "run.step.finished"})


def on_all_stream(event: Event) -> bool:
    """Whether ``GET /api/events`` carries ``event`` (API-9, REVIEW-QUEUE-10): run-level
    and review-level events and the ``changeset.*`` events of runs, plus the
    ``trigger.*`` events of profile streams (TRIGGERS-24), ``lane.*`` (LANES-2) and step
    starts and ends (UI-REFRESH-14)."""
    if event.type.startswith(
        ("trigger.", "notify.", "inbox.", "covers.", "ai.job.", "choice.ai_", "batch.")
    ):  # TRIGGERS-24, NOTIFY-4, DASHBOARD-15, COVERS-SEARCH-19, AI-CORE-19, BATCH-STEPS-19
        return True
    if event.run_id.startswith(PROFILE_STREAM_PREFIX):
        return False
    return (
        event.type in RUN_LEVEL_EVENTS
        or event.type in REVIEW_EVENTS
        or event.type in LANE_EVENTS
        or event.type in STEP_EVENTS
        or event.type.startswith("changeset.")
    )


MAX_SUBSCRIBER_QUEUE = 1000


class EventHub:
    """Fans persisted events out to SSE subscribers (API-8, API-9)."""

    def __init__(self, *, max_queue: int = MAX_SUBSCRIBER_QUEUE) -> None:
        self._subscribers: dict[asyncio.Queue[Event], str | None] = {}
        self._closed = asyncio.Event()
        self._max_queue = max_queue

    def subscribe(self, run_id: str | None) -> asyncio.Queue[Event]:
        """``run_id=None``: the events of every run that ``on_all_stream`` picks."""
        queue: asyncio.Queue[Event] = asyncio.Queue(maxsize=self._max_queue)
        self._subscribers[queue] = run_id
        return queue

    def unsubscribe(self, queue: asyncio.Queue[Event]) -> None:
        self._subscribers.pop(queue, None)

    def close(self) -> None:
        """The server is shutting down: every stream ends (CLI-6, B-068). An open stream
        would otherwise keep its connection, and with it the shutdown, waiting forever."""
        self._closed.set()

    @property
    def closed(self) -> bool:
        return self._closed.is_set()

    async def next(self, queue: asyncio.Queue[Event], timeout: float) -> Event | None:
        """The next event on ``queue``, or ``None`` once the hub is closed. Raises
        ``TimeoutError`` if neither happens within ``timeout`` seconds."""
        if self._closed.is_set():
            return None
        get = asyncio.ensure_future(queue.get())
        stop = asyncio.ensure_future(self._closed.wait())
        try:
            done, _ = await asyncio.wait(
                {get, stop}, timeout=timeout, return_when=asyncio.FIRST_COMPLETED
            )
        finally:
            for task in (get, stop):
                if not task.done():
                    task.cancel()
        if get in done:
            return get.result()
        if stop in done:
            return None
        raise TimeoutError

    def publish(self, event: Event) -> None:
        for queue, run_id in list(self._subscribers.items()):
            if run_id == event.run_id or (run_id is None and on_all_stream(event)):
                if queue.full():
                    with contextlib.suppress(asyncio.QueueEmpty):
                        queue.get_nowait()  # drop oldest for stalled subscriber
                with contextlib.suppress(asyncio.QueueFull):
                    queue.put_nowait(event)


@dataclass
class ServerState:
    config_root: Path
    db: AppDB
    supervisor: WorkerSupervisor
    previews: PreviewSupervisor
    registry: StepTypeRegistry
    keepalive: float
    hub: EventHub = field(default_factory=EventHub)
    triggers: TriggerManager | None = None
    notifications: NotificationService | None = None
    covers: CoverService = field(default_factory=lambda: CoverService())
    transcodes: Transcodes = field(default_factory=lambda: Transcodes())  # REVIEW-AUDIO-10
    ai: AIService | None = None  # C-AI-CORE
    batches: BatchScheduler | None = None  # F-BATCH-STEPS start rule
    keyring: KeyringStore = field(default_factory=lambda: SystemKeyring())  # F-SETTINGS


def server_state(request: Request) -> ServerState:
    state: ServerState = request.app.state.rifferr
    return state


State = Annotated[ServerState, Depends(server_state)]
"""Route parameter type for the shared server state."""


_log = logging.getLogger(__name__)


def publish_profile_event(
    state: ServerState, profile: str, type_: str, data: dict[str, JsonValue]
) -> None:
    """Store an event on the profile's stream and publish it (e.g. ``ai.job.*``)."""
    try:
        event = state.db.append_next(profile_stream(profile), type_, data)
    except Exception:
        _log.exception("could not store %s", type_)
        return
    state.hub.publish(event)
