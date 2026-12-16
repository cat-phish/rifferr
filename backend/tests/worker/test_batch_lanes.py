"""F-BATCH-STEPS in the worker and supervisor: ``waiting_batch``, cancel, send-back
(BATCH-STEPS-4, -16)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from rifferr.appdb import AppLanes
from tests.conftest import wf
from tests.worker.test_gates import RUN, TAG, Harness, serving

BATCH = "{id: rg, uses: test.batch, batch: {}}"
CHECK_ALL = "{id: check, uses: review, with: {message: 'Check $album'}}"
CHECK_A = (
    "{id: check, uses: review, when: 'album:A', with: {message: 'Check $album', on_reject: stop}}"
)


@pytest.fixture
async def h(tmp_path: Path) -> AsyncIterator[Harness]:
    harness = Harness(tmp_path)
    async with serving(harness):
        yield harness
    harness.db.close()


def lanes(h: Harness) -> dict[str, tuple[str, list[str]]]:
    return {
        lane.label: (lane.state, [hold.kind for hold in lane.holds])
        for lane in AppLanes(h.db).load(RUN).values()
    }


async def parked(h: Harness, source: str, *albums: str) -> None:
    for name in albums:
        h.album(name)
    h.submit(source)
    await h.until(lambda: h.state() == "waiting_batch")


async def test_BATCH_STEPS_4_parked_run_is_waiting_batch_and_lanes_persist(h: Harness) -> None:
    await parked(h, wf(TAG, BATCH), "A", "B")
    assert lanes(h) == {"A": ("waiting", ["batch"]), "B": ("waiting", ["batch"])}
    assert [e.data["after"] for e in h.events("run.waiting_batch")] == ["tag"]
    assert h.events("run.waiting_review") == []
    assert "batch: A,B" not in h.logs()  # the step itself never ran in the run


async def test_BATCH_STEPS_16_cancel_ends_parked_lanes_cancelled(h: Harness) -> None:
    await parked(h, wf(TAG, BATCH), "A", "B")
    await h.supervisor.cancel(RUN)
    assert h.state() == "cancelled"
    assert {label: state for label, (state, _) in lanes(h).items()} == {
        "A": "cancelled",
        "B": "cancelled",
    }


async def test_BATCH_STEPS_4_reject_leaving_only_parked_lanes_is_waiting_batch(
    h: Harness,
) -> None:
    for name in ("A", "B"):
        h.album(name)
    h.submit(wf(TAG, CHECK_A, BATCH))
    await h.until(lambda: h.state() == "waiting_review")
    await h.until(lambda: lanes(h).get("B") == ("waiting", ["batch"]))
    await h.supervisor.decide_gate(h.gate().id, "reject", by="ui")
    assert h.state() == "waiting_batch"
    assert lanes(h)["A"][0] == "rejected"
    assert h.events("run.waiting_batch")[-1].data["lanes"] == [
        lane.key for lane in AppLanes(h.db).load(RUN).values() if lane.label == "B"
    ]


async def test_BATCH_STEPS_16_send_back_clears_the_batch_hold(h: Harness) -> None:
    for name in ("A", "B"):
        h.album(name)
    h.submit(wf(TAG, CHECK_ALL, BATCH))
    await h.until(lambda: h.state() == "waiting_review")
    await h.supervisor.decide_gate(h.gate().id, "continue", by="ui")
    await h.until(lambda: h.state() == "waiting_batch")
    key = {lane.label: lane.key for lane in AppLanes(h.db).load(RUN).values()}
    await h.supervisor.send_back(RUN, key["A"], "check")
    await h.until(lambda: any(g.state == "pending" for g in h.gates.for_run(RUN)))
    await h.until(lambda: h.state() == "waiting_review")
    assert lanes(h) == {"A": ("waiting", ["gate"]), "B": ("waiting", ["batch"])}
    assert "A: sent back to check" in h.logs()
    (again,) = [g for g in h.gates.for_run(RUN) if g.state == "pending"]
    await h.supervisor.decide_gate(again.id, "continue", by="ui")
    await h.until(lambda: h.state() == "waiting_batch")
    assert lanes(h) == {"A": ("waiting", ["batch"]), "B": ("waiting", ["batch"])}
