"""Edits held at an `edit: true` review gate (S-REVIEW REVIEW-13 .. -15)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from rifferr.appdb import AppLanes, GateResolvedError
from rifferr.core.changeset import FieldChange, TargetRef
from rifferr.core.review import HeldEdit, ReviewGate
from rifferr.core.selection import Selection
from rifferr.worker.protocol import WorkerCommand
from tests.conftest import wf
from tests.worker.test_gates import AFTER, TAG, Harness, gate_with, serving

EDIT_GATE = wf(TAG, gate_with(edit="true", show="[label]"), AFTER)


@pytest.fixture
async def h(tmp_path: Path) -> AsyncIterator[Harness]:
    harness = Harness(tmp_path)
    async with serving(harness):
        yield harness
    harness.db.close()


def album_id(h: Harness, name: str) -> str:
    return next(a.id for a in h.backend.query(Selection()) if a.fields["album"] == name)


def field(h: Harness, name: str, key: str) -> object:
    return next(a for a in h.backend.query(Selection()) if a.fields["album"] == name).fields.get(
        key
    )


def held(h: Harness, name: str, key: str, old: object, new: object) -> HeldEdit:
    aid = album_id(h, name)
    return HeldEdit(
        target=TargetRef(scope="album", id=aid),
        album=aid,
        changes=[FieldChange(field=key, old=old, new=new)],  # type: ignore[arg-type]
    )


async def gate_job_done(h: Harness, before: int) -> str:
    def done() -> bool:
        jobs = [j for j in h.db.jobs("main") if j.kind == "gate_apply"]
        return len(jobs) > before and jobs[-1].state in ("succeeded", "failed")

    await h.until(done)
    return [j for j in h.db.jobs("main") if j.kind == "gate_apply"][-1].state


async def test_REVIEW_14_edits_are_held_not_written(h: Harness) -> None:
    gate = await h.waiting(EDIT_GATE)
    assert gate.edit
    h.gates.set_edits(gate.id, [held(h, "A", "label", "L", "Apple")])
    stored = h.gates.get(gate.id)
    assert stored is not None
    assert stored.edits[0].changes[0].new == "Apple"
    assert field(h, "A", "label") == "L"  # nothing written while pending


async def test_REVIEW_15_continue_writes_the_held_edits_then_goes_on(h: Harness) -> None:
    gate = await h.waiting(EDIT_GATE)
    h.gates.set_edits(gate.id, [held(h, "A", "label", "L", "Apple")])
    await h.supervisor.decide_gate(gate.id, "continue", by="ui")
    assert await gate_job_done(h, 0) == "succeeded"
    await h.until(lambda: h.state() == "succeeded")
    assert field(h, "A", "label") == "Apple"
    assert "after: continue" in h.logs()
    decided: ReviewGate | None = h.gates.get(gate.id)
    assert decided is not None
    assert decided.state == "continued"
    applied = [
        s for s in h.changesets.for_run(gate.run_id, "applied") if s.changeset.step_id == "check"
    ]
    assert applied  # journaled with the run, so it can be undone with it


async def test_REVIEW_15_a_conflicting_edit_writes_nothing_and_keeps_waiting(h: Harness) -> None:
    gate = await h.waiting(EDIT_GATE)
    # The reviewer saw "X", but the album says "L": the edit conflicts.
    h.gates.set_edits(
        gate.id,
        [held(h, "A", "label", "X", "Apple"), held(h, "A", "album", "A", "A2")],
    )
    await h.supervisor.decide_gate(gate.id, "continue", by="ui")
    assert await gate_job_done(h, 0) == "failed"
    assert field(h, "A", "label") == "L"
    assert field(h, "A", "album") == "A"  # the other edit wasn't written either
    stored = h.gates.get(gate.id)
    assert stored is not None
    assert stored.state == "pending"
    assert len(stored.edits) == 2  # still held
    assert h.state() == "waiting_review"
    job = [j for j in h.db.jobs("main") if j.kind == "gate_apply"][-1]
    assert "label" in (job.error or "")


async def test_REVIEW_15_reject_discards_the_held_edits(h: Harness) -> None:
    gate = await h.waiting(EDIT_GATE)
    h.gates.set_edits(gate.id, [held(h, "A", "label", "L", "Apple")])
    await h.supervisor.decide_gate(gate.id, "reject", by="ui")
    await h.until(lambda: h.state() == "cancelled")
    assert field(h, "A", "label") == "L"
    assert not [j for j in h.db.jobs("main") if j.kind == "gate_apply"]


# -- REVIEW-POLISH-9: one gate per album, decided while the run is busy ------------------


async def two_gates(h: Harness, source: str) -> tuple[ReviewGate, ReviewGate]:
    """A two-album run waiting on one `edit: true` gate per album, with the worker's
    wake-ups held back so later decisions find the run queued, not waiting."""
    h.album("A")
    h.album("B")
    h.submit(source)
    await h.until(lambda: h.state() == "waiting_review")
    a, b = sorted(h.gates.for_run(gate_run(h)), key=lambda g: g.albums[0].label)

    async def held_back(profile: str) -> None:
        pass

    h.supervisor.wake = held_back  # type: ignore[method-assign]
    return a, b


def gate_run(h: Harness) -> str:
    job = next(j for j in h.db.jobs("main") if j.kind == "run")
    assert job.run is not None
    return job.run


async def resume(h: Harness) -> None:
    h.queue.put_nowait(WorkerCommand(kind="start_run", profile="main"))
    await h.until(lambda: "run.finished" in h.types())


def lane_states(h: Harness) -> dict[str, str]:
    return {lane.label: lane.state for lane in AppLanes(h.db).load(gate_run(h)).values()}


async def test_REVIEW_POLISH_9_second_gate_continues_while_the_run_is_queued(h: Harness) -> None:
    a, b = await two_gates(h, EDIT_GATE)
    await h.supervisor.decide_gate(a.id, "continue", by="ui")
    assert h.state() == "queued"
    await h.supervisor.decide_gate(b.id, "continue", by="ui")  # was 409 not_waiting
    await resume(h)
    assert h.state() == "succeeded"
    assert sum(line.endswith("after: continue") for line in h.logs()) >= 1
    assert set(lane_states(h).values()) == {"done"}
    assert not [g for g in h.gates.for_run(gate_run(h)) if g.state == "pending"]


async def test_REVIEW_POLISH_9_undo_reject_then_continue_before_the_worker_runs(
    h: Harness,
) -> None:
    a, b = await two_gates(h, wf(TAG, gate_with(edit="true", on_reject="undo"), AFTER))
    await h.supervisor.decide_gate(b.id, "reject", by="ui")
    await h.supervisor.decide_gate(a.id, "continue", by="ui")
    assert h.state() == "queued"
    await resume(h)
    assert h.state() == "succeeded"  # not stranded in waiting_review
    assert h.labels() == {"A": "L", "B": None}  # only B's changes were undone
    states = lane_states(h)
    assert sorted(states.values()) == ["done", "rejected"]
    (reject_job,) = [j for j in h.db.jobs("main") if j.kind == "review_reject"]
    assert reject_job.state == "succeeded"


async def test_REVIEW_POLISH_9_stop_reject_while_the_run_is_queued(h: Harness) -> None:
    a, b = await two_gates(h, EDIT_GATE)
    await h.supervisor.decide_gate(a.id, "continue", by="ui")
    await h.supervisor.decide_gate(b.id, "reject", by="ui")  # was 409 not_waiting
    with pytest.raises(GateResolvedError):
        await h.supervisor.decide_gate(b.id, "continue", by="ui")
    await resume(h)
    assert h.state() == "succeeded"
    assert h.labels() == {"A": "L", "B": "L"}  # stop keeps what was applied (REVIEW-8)
    assert sorted(lane_states(h).values()) == ["done", "rejected"]
