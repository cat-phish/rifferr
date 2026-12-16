"""What a resumed run needs from its stored events: the records of the steps it already
ran and the settings its last job used (RUN-14, SETTINGS-9). Moved out of
``worker/process.py``."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime

from rifferr.engine.events import Event
from rifferr.engine.run import FailedTarget, PassRecord, StepRecord


def previous_settings(events: Iterable[Event]) -> dict[str, str] | None:
    """The settings hashes the run's latest job recorded (SETTINGS-9), or ``None`` when no
    job recorded any, such as a run started before this was added."""
    found: dict[str, str] | None = None
    for e in events:
        if e.type in ("run.started", "run.resumed"):
            stamp = e.data.get("settings")
            if isinstance(stamp, dict):
                found = {str(k): str(v) for k, v in stamp.items()}
    return found


def step_records(events: Iterable[Event]) -> dict[str, StepRecord]:
    """Records of finished steps, rebuilt from a run's stored events (RUN-14)."""
    uses: dict[str, str] = {}
    started: dict[str, datetime] = {}
    records: dict[str, StepRecord] = {}
    for e in events:
        if e.step_id is None:
            continue
        if e.type == "run.step.started":
            uses[e.step_id] = str(e.data.get("uses", ""))
            started[e.step_id] = e.ts
        elif e.type == "review.resolved" and e.step_id in records:
            # The decision shows on the gate step's record (REVIEW-7).
            record = records[e.step_id]
            for key in ("decision", "decided_by", "decided_at", "note"):
                value = e.data.get(key)
                if isinstance(value, str):
                    record.outputs[key] = value
                    if record.passes:  # the latest pass is the gate's (LANES-4)
                        record.passes[-1].outputs[key] = value
        elif e.type == "run.step.finished":
            data = e.data
            outputs = data.get("outputs") or {}
            failed = data.get("failed_targets") or []
            assert isinstance(outputs, dict)
            assert isinstance(failed, list)
            error = data.get("error")
            previous = records.get(e.step_id)
            record = StepRecord(
                id=e.step_id,
                uses=uses.get(e.step_id, ""),
                status=data.get("status"),  # type: ignore[arg-type]
                outputs={
                    str(k): v for k, v in outputs.items() if isinstance(v, str | int | float | bool)
                },
                failed_targets=[
                    FailedTarget(str(f.get("target")), str(f.get("message")))
                    for f in failed
                    if isinstance(f, dict)
                ],
                error=error if isinstance(error, str) else None,
                started_at=started.get(e.step_id),
                finished_at=e.ts,
                passes=list(previous.passes) if previous is not None else [],
            )
            number = data.get("pass")
            lanes = data.get("lanes")
            record.passes.append(  # LANES-4: one entry per pass
                PassRecord(
                    number=number if isinstance(number, int) else len(record.passes) + 1,
                    lanes=lanes if isinstance(lanes, int) else 0,
                    status=record.status,
                    outputs=dict(record.outputs),
                    error=record.error,
                    started_at=record.started_at,
                    finished_at=record.finished_at,
                )
            )
            records[e.step_id] = record
    return records
