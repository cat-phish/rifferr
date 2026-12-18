"""Migration 028: runs suspended before C-LANES get their ``run_lanes`` rows."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import pytest

import rifferr.appdb_migrate
from rifferr.appdb import AppLanes, migrate, migrations
from rifferr.core.selection import Selection
from tests.conftest import wf
from tests.worker.test_gates import GATE, RUN, Harness, serving

AFTER = "{id: after, uses: test.per-album}"
# Album fields give album targets; item fields give item-only ChangeSets, whose album
# the app DB doesn't know.
ALBUM_EDIT = "{id: comp, uses: test.propose, with: {set: {genre: Pop}}}"
ITEM_EDIT = "{id: comp, uses: test.propose, with: {item_set: {title: New}}}"


JOB_COLUMNS = next(m for m in migrations() if m[0] == 30)


@pytest.fixture
async def h(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Harness]:
    """A worker on an app DB that doesn't have migration 028 yet. Today's worker needs
    the job columns of migration 030 (step_order, BATCH-STEPS-11), so they are added by hand."""
    before = migrations()[:27]
    with monkeypatch.context() as m:
        m.setattr(rifferr.appdb_migrate, "migrations", lambda: before)
        harness = Harness(tmp_path)
    harness.db._conn.executescript(JOB_COLUMNS[2])  # pyright: ignore[reportPrivateUsage]
    async with serving(harness):
        yield harness
    harness.db.close()


async def suspended_before_lanes(h: Harness, held_step: str, *albums: str) -> None:
    """A waiting run as the pre-C-LANES code left it: holds in the job payload, no lanes."""
    for name in albums:
        h.album(name)
    h.submit(wf(held_step, AFTER))
    await h.until(lambda: h.state() == "waiting_review")
    h.db._conn.execute("DELETE FROM run_lanes")  # pyright: ignore[reportPrivateUsage]


def upgrade(h: Harness) -> None:
    rest = [m for m in migrations() if m != JOB_COLUMNS]
    with pytest.MonkeyPatch.context() as m:
        m.setattr(rifferr.appdb_migrate, "migrations", lambda: rest)
        migrate(h.db._conn)  # pyright: ignore[reportPrivateUsage]


def processed(h: Harness) -> list[str]:
    return sorted(line for line in h.logs() if line.startswith("processed"))


@pytest.mark.parametrize("edit", [ALBUM_EDIT, ITEM_EDIT], ids=["album", "item-only"])
async def test_LANES_8_backfilled_run_is_reviewable_and_requeued(h: Harness, edit: str) -> None:
    await suspended_before_lanes(h, edit, "A", "B")
    first, second = (s.changeset.id for s in h.changesets.for_run(RUN, "proposed"))
    assert h.changesets.waiting("main") == []  # the bug: gone from the review queue

    upgrade(h)

    assert {s.changeset.id for s in h.changesets.waiting("main")} == {first, second}
    job = await h.supervisor.decide(first, accept=True, by="ui")
    await h.until(lambda: (j := h.db.job(job)) is not None and j.state == "succeeded")
    assert h.state() == "waiting_review"  # as before C-LANES: every hold must be decided
    assert processed(h) == []
    await h.supervisor.decide(second, accept=False, by="ui")
    await h.until(lambda: h.state() == "succeeded")
    assert processed(h) == ["processed A", "processed B"]  # the later step ran for both
    assert len(h.backend.query(Selection())) == 2


@pytest.mark.parametrize(("decision", "ends"), [("continue", "succeeded"), ("reject", "cancelled")])
async def test_LANES_11_backfilled_gate_can_be_decided(
    h: Harness, decision: str, ends: str
) -> None:
    await suspended_before_lanes(h, GATE, "A", "B")
    upgrade(h)
    await h.supervisor.decide_gate(h.gate().id, decision, by="ui")  # type: ignore[arg-type]
    await h.until(lambda: h.state() == ends)


async def test_LANES_8_backfill_leaves_runs_with_lanes_alone(h: Harness) -> None:
    h.album("A")
    h.submit(wf(ALBUM_EDIT, AFTER))
    await h.until(lambda: h.state() == "waiting_review")
    lanes = AppLanes(h.db).load(RUN)
    upgrade(h)
    assert AppLanes(h.db).load(RUN) == lanes


async def test_LANES_8_backfill_skips_a_run_it_cannot_read(h: Harness) -> None:
    await suspended_before_lanes(h, ALBUM_EDIT, "A")
    h.db._conn.execute(  # pyright: ignore[reportPrivateUsage]
        "UPDATE jobs SET payload = json_set(payload, '$.resume_after', 'nope')"
    )
    upgrade(h)  # does not stop the server from starting
    assert AppLanes(h.db).load(RUN) == {}
    assert h.state() == "waiting_review"
