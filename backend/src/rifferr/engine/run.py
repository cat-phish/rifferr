"""Run and step records with the run state machine (RUN-1, RUN-11)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Literal

Scalar = str | int | float | bool
StepStatus = Literal["pending", "running", "succeeded", "failed", "skipped", "cancelled"]


class RunState(StrEnum):
    queued = "queued"
    running = "running"
    waiting_review = "waiting_review"
    waiting_batch = "waiting_batch"
    """Only lanes parked at batch steps wait; no person needed (F-BATCH-STEPS -4)."""
    succeeded = "succeeded"
    failed = "failed"
    cancelled = "cancelled"


_ALLOWED: dict[RunState, frozenset[RunState]] = {
    RunState.queued: frozenset({RunState.running, RunState.cancelled}),
    # F-WORKER WORKER-14: running -> queued when a server shutdown interrupts the run.
    RunState.running: frozenset(
        {
            RunState.succeeded,
            RunState.failed,
            RunState.cancelled,
            RunState.waiting_review,
            RunState.waiting_batch,
            RunState.queued,
        }
    ),
    # RUN-14: suspended on holds (pending ChangeSets, review gates), no worker held.
    RunState.waiting_review: frozenset({RunState.queued, RunState.cancelled}),
    RunState.waiting_batch: frozenset({RunState.queued, RunState.cancelled}),
    RunState.succeeded: frozenset(),
    RunState.failed: frozenset(),
    RunState.cancelled: frozenset(),
}
FINISHED = frozenset({RunState.succeeded, RunState.failed, RunState.cancelled})


class InvalidTransitionError(RuntimeError):
    pass


@dataclass(frozen=True)
class FailedTarget:
    target: str
    message: str
    stop_lane: bool = False


@dataclass
class PassRecord:
    """One pass of a step over the lanes that had reached it (C-LANES LANES-4)."""

    number: int
    lanes: int
    status: StepStatus
    outputs: dict[str, Scalar] = field(default_factory=dict[str, Scalar])
    error: str | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None


@dataclass
class StepRecord:
    """A step's latest pass, plus every pass (``passes``)."""

    id: str
    uses: str
    status: StepStatus = "pending"
    outputs: dict[str, Scalar] = field(default_factory=dict[str, Scalar])
    failed_targets: list[FailedTarget] = field(default_factory=list[FailedTarget])
    error: str | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None
    passes: list[PassRecord] = field(default_factory=list[PassRecord])

    def outputs_of(self, number: int | None) -> dict[str, Scalar]:
        """The outputs of pass ``number`` (the latest when ``None`` or unknown)."""
        for p in self.passes:
            if p.number == number:
                return p.outputs
        return self.outputs


@dataclass
class Run:
    id: str
    workflow: str
    workflow_hash: str
    profile: str
    created_at: datetime
    steps: list[StepRecord]
    vars: dict[str, str]
    trusted: bool = False
    input: str = ""
    """``{{ run.input }}``: the folder the trigger gave, or the workflow's ``input``."""
    trigger: str = "manual"
    """``{{ run.trigger }}``: manual, watch, schedule or webhook (F-TRIGGERS)."""
    state: RunState = RunState.queued
    started_at: datetime | None = None
    finished_at: datetime | None = None
    last_seq: int = 0
    suspended_after: str | None = None
    """Step id the run is suspended after while ``waiting_review`` (RUN-14)."""
    holds: list[str] = field(default_factory=list[str])
    """ChangeSet ids the suspended run waits for (RUN-14)."""
    gates: list[str] = field(default_factory=list[str])
    """Review gate ids the suspended run waits for (RUN-14, S-REVIEW)."""
    called_hashes: dict[str, str] = field(default_factory=dict[str, str])
    """Called workflow file -> SHA-256 of the text the run uses (SUBWORKFLOW-15)."""

    def transition(self, to: RunState) -> None:
        if to not in _ALLOWED[self.state]:
            raise InvalidTransitionError(f"run {self.id}: can't go from {self.state} to {to}")
        self.state = to

    @property
    def finished(self) -> bool:
        return self.state in FINISHED
