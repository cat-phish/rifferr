"""F-IN-PLACE through the worker: reviewed changes and gates on albums another run
imported (IN-PLACE-8)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from rifferr.backends.base import RUN_MARKER
from rifferr.core.selection import Selection
from rifferr.engine import StepTypeRegistry
from rifferr.steps.library_select import LibrarySelectStep
from rifferr.steps.review import ReviewStep
from tests.engine.steps import ALL
from tests.worker.conftest import wf
from tests.worker.test_gates import RUN, Harness, serving

IMPORTED_BY = "01IMPORTRUN000000000000000"


@pytest.fixture
async def h(tmp_path: Path) -> AsyncIterator[Harness]:
    harness = Harness(tmp_path)
    harness.worker.registry = StepTypeRegistry([*ALL, ReviewStep(), LibrarySelectStep()])
    async with serving(harness):
        yield harness
    harness.db.close()


def fields(h: Harness) -> dict[str, dict[str, object]]:
    return {str(a.fields["album"]): dict(a.fields) for a in h.backend.query(Selection())}


async def test_IN_PLACE_8_reviewed_changes_and_gates_apply_in_place(h: Harness) -> None:
    for name in ("A", "B"):
        h.backend.add_album({"album": name, RUN_MARKER: IMPORTED_BY, "items": [{"title": "t"}]})
    h.submit(
        wf(
            "{id: select, uses: library.select}",
            "{id: tag, uses: test.propose, with: {set: {label: L}}}",
            "{id: check, uses: review, with: {message: 'Check $album'}}",
        )
    )
    await h.until(lambda: h.state() == "waiting_review")
    proposed = h.changesets.for_run(RUN, "proposed")
    assert len(proposed) == 2  # one per album lane
    for stored in proposed:
        await h.until(lambda: h.state() == "waiting_review")
        await h.supervisor.decide(stored.changeset.id, accept=True, by="ui")
    # WORKER-16: the run may resume once for both albums (one gate) or once per album.
    while h.state() != "succeeded":
        await h.until(
            lambda: (
                h.state() == "succeeded"
                or (h.state() == "waiting_review" and bool(h.gates.pending(run_id=RUN)))
            )
        )
        for gate in h.gates.pending(run_id=RUN):
            await h.supervisor.decide_gate(gate.id, "continue", by="ui")
    await h.until(lambda: h.state() == "succeeded")
    after = fields(h)
    assert after["A"]["label"] == "L"
    assert after["B"]["label"] == "L"
    assert after["A"][RUN_MARKER] == IMPORTED_BY  # still the importing run's album
