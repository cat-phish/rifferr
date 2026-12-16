"""Batch steps across runs (F-BATCH-STEPS, ADR-001): which steps may be batch steps,
and parking a pass's lanes at one.

A batch step doesn't run inside a run's pass. The lanes its ``when:`` matches wait there
("parked", hold kind ``batch``); later one ``batch`` job runs the step for parked lanes of
all runs at that step. The others skip the step and go on in the same pass.
"""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Final, Protocol

from pydantic import JsonValue

from rifferr.core.workflow import Workflow
from rifferr.engine.lanes import Hold, Lane

BATCH_HOLD: Final = "batch"


def is_batchable(step_type: object, with_: Mapping[str, Any]) -> bool:
    """Whether a step may set ``batch:`` (BATCH-STEPS-2): the type's ``batchable``, a
    bool or a function of the raw ``with:``. A run-level step never is."""
    from rifferr.engine.steps import is_run_level  # steps imports this module

    flag = getattr(step_type, "batchable", False)
    allowed = bool(flag(with_)) if callable(flag) else bool(flag)
    return allowed and not is_run_level(step_type, with_)


def default_chunk() -> int:
    """Albums per chunk when ``batch.chunk`` isn't set (BATCH-STEPS-1): the CPUs this
    process may use, else all CPUs, else 1."""
    count = getattr(os, "process_cpu_count", os.cpu_count)()
    return count or os.cpu_count() or 1


def chunk_size(workflow: Workflow, step_id: str) -> int:
    """The step's ``batch.chunk``, else ``default_chunk()`` (BATCH-STEPS-1, -7)."""
    spec = next((s for s in workflow.steps if s.id == step_id), None)
    size = spec.batch.chunk if spec is not None and spec.batch is not None else None
    return size or default_chunk()


def batch_ref(workflow: str, step_id: str) -> str:
    """The ref of a parked lane's hold: ``<workflow>:<step_id>`` (BATCH-STEPS-3)."""
    return f"{workflow}:{step_id}"


@dataclass(frozen=True)
class Parked:
    """Where a parked lane's batch is (BATCH-STEPS-6, -7): the step's ``with:`` and ``when:``
    as its run resolved them, kept from parking until the chunk runs them."""

    run_id: str
    key: str
    """The lane's key (album id)."""
    profile: str
    workflow: str
    step_id: str
    params: dict[str, JsonValue]
    """The step's ``with:`` after ``{{ }}`` interpolation, validated (``model_dump``)."""
    query: str
    """The step's ``when:`` after interpolation."""
    parked_at: datetime

    @property
    def params_hash(self) -> str:
        """Lanes of one step with the same hash run in the same batch (BATCH-STEPS-6)."""
        text = json.dumps({"with": self.params, "when": self.query}, sort_keys=True)
        return hashlib.sha256(text.encode()).hexdigest()[:16]


class ParkStore(Protocol):
    """Where parked lanes' batches are kept (the app DB's ``batch_parks``)."""

    def park(self, parked: Iterable[Parked]) -> None: ...


@dataclass
class InMemoryParks:
    by_lane: dict[tuple[str, str], Parked] = field(default_factory=dict[tuple[str, str], Parked])

    def park(self, parked: Iterable[Parked]) -> None:
        for p in parked:
            self.by_lane[(p.run_id, p.key)] = p


def park(
    lanes: Iterable[Lane], matched: set[str], where: Parked, nxt: str | None
) -> tuple[list[Lane], list[Lane]]:
    """Park the lanes whose album ``matched`` the step's ``when:`` (they wait at
    ``where.step_id``); the others skip the step and move to ``nxt``. Returns (parked,
    skipped)."""
    ref, step_id = batch_ref(where.workflow, where.step_id), where.step_id
    parked: list[Lane] = []
    skipped: list[Lane] = []
    for lane in lanes:
        if lane.key in matched:
            lane.state, lane.holds = "waiting", [Hold(BATCH_HOLD, ref)]
            parked.append(lane)
        else:
            lane.steps[step_id] = "skipped"
            lane.position = nxt
            skipped.append(lane)
    return parked, skipped


def only_parked(lanes: Iterable[Lane]) -> bool:
    """Every waiting lane waits only at a batch step (BATCH-STEPS-4: ``waiting_batch``)."""
    waiting = [lane for lane in lanes if lane.state == "waiting"]
    return bool(waiting) and all(hold.kind == BATCH_HOLD for lane in waiting for hold in lane.holds)


def parked_data(lanes: Iterable[Lane]) -> dict[str, JsonValue]:
    """``run.waiting_batch`` data for a run whose waiting lanes are all parked, when the
    server (not the engine) finds it so, e.g. after a lane was sent back (BATCH-STEPS-4)."""
    keys: list[JsonValue] = [lane.key for lane in lanes if lane.state == "waiting"]
    return {"after": None, "changesets": [], "gates": [], "lanes": keys}  # after: unknown here
