"""Run events and the sink that persists them (RUN-6, RUN-7)."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from datetime import datetime
from typing import Protocol

from pydantic import BaseModel, ConfigDict, Field, JsonValue

#: Event types the engine owns. Steps emit other ``run.step.*`` types.
ENGINE_EVENTS = frozenset(
    {
        "run.started",
        "run.resumed",
        "run.settings_changed",  # F-SETTINGS SETTINGS-9
        "run.step.started",
        "run.step.finished",
        "run.waiting_review",
        "run.waiting_batch",  # F-BATCH-STEPS BATCH-STEPS-4
        "run.interrupted",  # F-WORKER WORKER-14
        "run.finished",
        # C-CHANGESET (CHANGESET-5)
        "changeset.proposed",
        "changeset.applied",
        "changeset.rejected",
        "changeset.conflicted",
        "changeset.undone",
        "changeset.undo_incomplete",  # S-LIBRARY-MOVE LIBRARY-MOVE-13
        # S-REVIEW
        "review.requested",
        "review.resolved",
        # F-IMPORT-UI (IMPORT-UI-6, -12)
        "import.requested",
        "import.resolved",
        # C-LANES (LANES-2)
        "lane.started",
        "lane.waiting",
        "lane.resumed",
        "lane.finished",
        # F-TAG-GRID: a job without a run finished (profile stream)
        "job.finished",
        # S-FILES-CLEANUP (FILES-CLEANUP-14)
        "cleanup.requested",
        "cleanup.resolved",
        # S-COVERS-SEARCH (COVERS-SEARCH-14, -21)
        "cover.requested",
        "cover.resolved",
        # S-TAGS-CHOOSE (TAGS-CHOOSE-3, -5)
        "choice.requested",
        "choice.resolved",
        "choice.ai_suggested",  # F-AI-SUGGEST AI-SUGGEST-9
        # C-AI-CORE (AI-CORE-15)
        "ai.request",
        "ai.response",
        "ai.rejected",
        # S-LIBRARY-MOVE (LIBRARY-MOVE-5a)
        "move.requested",
        "move.resolved",
        "changeset.replanned",  # LIBRARY-MOVE-19
        # S-NOTIFY (NOTIFY-4)
        "notify.sent",
        "notify.failed",
    }
)

PROFILE_STREAM_PREFIX = "profile:"


def profile_stream(profile: str) -> str:
    """The event stream of a profile's work that has no run: manual ChangeSets and
    their undo (TAG-GRID-9). Stored like a run's stream, under this id."""
    return PROFILE_STREAM_PREFIX + profile


class Event(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    seq: int
    ts: datetime
    run_id: str
    type: str
    step_id: str | None = None
    data: dict[str, JsonValue] = Field(default_factory=dict[str, JsonValue])


class EventSink(Protocol):
    """Durable event storage. ``append`` must persist before returning."""

    def append(self, event: Event) -> None: ...

    def since(self, run_id: str, seq: int) -> Iterable[Event]:
        """Events of ``run_id`` with ``seq`` greater than ``seq``, in order."""
        ...


class BatchEventSink(EventSink, Protocol):
    def append_many(self, events: Sequence[Event]) -> list[str | None]:
        """Persist ``events`` together, in order, before returning. One that is out of
        order is left out and its reason returned in its place; the others are kept."""
        ...


class InMemoryEventSink:
    def __init__(self) -> None:
        self._events: dict[str, list[Event]] = {}

    def append(self, event: Event) -> None:
        events = self._events.setdefault(event.run_id, [])
        expected = len(events) + 1
        if event.seq != expected:
            raise ValueError(f"run {event.run_id}: expected seq {expected}, got {event.seq}")
        events.append(event)

    def since(self, run_id: str, seq: int) -> Iterable[Event]:
        return list(self._events.get(run_id, [])[max(seq, 0) :])
