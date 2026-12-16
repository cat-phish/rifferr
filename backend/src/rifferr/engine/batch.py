"""Batch steps across runs (F-BATCH-STEPS, ADR-001): which steps may be batch steps,
and parking a pass's lanes at one.

A batch step doesn't run inside a run's pass. The lanes its ``when:`` matches wait there
("parked", hold kind ``batch``); later one ``batch`` job runs the step for parked lanes of
all runs at that step. The others skip the step and go on in the same pass.
"""

from __future__ import annotations

import os
from collections.abc import Iterable, Mapping
from typing import Any, Final

from pydantic import JsonValue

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


def batch_ref(workflow: str, step_id: str) -> str:
    """The ref of a parked lane's hold: ``<workflow>:<step_id>`` (BATCH-STEPS-3)."""
    return f"{workflow}:{step_id}"


def park(
    lanes: Iterable[Lane], matched: set[str], ref: str, step_id: str, nxt: str | None
) -> tuple[list[Lane], list[Lane]]:
    """Park the lanes whose album ``matched`` the step's ``when:`` (they wait at
    ``step_id``); the others skip the step and move to ``nxt``. Returns (parked, skipped)."""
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
