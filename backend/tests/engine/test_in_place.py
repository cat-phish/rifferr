"""F-IN-PLACE: workflows that work on albums already in the library (engine side)."""

from __future__ import annotations

import pytest

from rifferr.backends.base import RUN_MARKER
from rifferr.core.selection import Selection
from rifferr.engine import RunState, StepTypeRegistry
from rifferr.engine.executor import RunValidationError
from rifferr.engine.lanes import Lane
from rifferr.steps.library_select import LibrarySelectStep
from tests.engine.conftest import Harness
from tests.engine.steps import ALL
from tests.engine.test_lanes import SEEN, data, lanes, resume, wf


@pytest.fixture(autouse=True)
def _registry(h: Harness) -> None:
    h.engine.registry = StepTypeRegistry([*ALL, LibrarySelectStep()])


def library(h: Harness, *names: str, marker: str = "01IMPORTRUN") -> dict[str, str]:
    """Albums imported earlier by another run, ``added`` in the order given."""
    return {
        name: h.backend.add_album(
            {
                "album": name,
                "albumartist": "Artist",
                "added": float(i),
                RUN_MARKER: marker,
                "items": [{"title": "t"}],
            }
        ).id
        for i, name in enumerate(names)
    }


def select(query: str = "", **extra: object) -> str:
    more = "".join(f", {k}: {v}" for k, v in extra.items())
    return f"{{id: select, uses: library.select, with: {{query: '{query}'{more}}}}}"


async def test_IN_PLACE_1_selects_by_query_sorted_and_limited(h: Harness) -> None:
    library(h, "C", "A", "B")
    h.backend.add_album({"album": "X", "albumartist": "Else", "items": [{"title": "t"}]})
    run = h.run(wf(select("albumartist:Artist", limit=2), SEEN))
    await h.engine.execute(run)
    assert run.state is RunState.succeeded
    assert h.logs(run)[-1] == "seen: A,C"  # oldest added first (C, A), then the limit: not B
    out = run.steps[0].outputs
    assert out == {"selected": 2, "matched": 3, "busy": 0, "seen": 0}


async def test_IN_PLACE_1_order_descending_and_nothing_changed(h: Harness) -> None:
    ids = library(h, "A", "B")
    before = {a.id: dict(a.fields) for a in h.backend.query(Selection())}
    run = h.run(wf(select(order="added-", limit=1), SEEN))
    await h.engine.execute(run)
    assert h.logs(run)[-1] == "seen: B"
    after = {a.id: dict(a.fields) for a in h.backend.query(Selection())}
    assert after == before  # rifferr_run kept: the album still belongs to its import run
    assert after[ids["B"]][RUN_MARKER] == "01IMPORTRUN"


async def test_IN_PLACE_2_limit_defaults_to_200_and_all_takes_every_match(h: Harness) -> None:
    library(h, *(f"A{i:03}" for i in range(205)))
    run = h.run(wf(select(), SEEN))
    await h.engine.execute(run)
    assert run.steps[0].outputs["selected"] == 200
    every = h.run(wf(select(all="true"), SEEN))
    await h.engine.execute(every)
    assert every.steps[0].outputs["selected"] == 205


async def test_IN_PLACE_3_lanes_are_the_selected_albums_only(h: Harness) -> None:
    library(h, "A", "B")
    run = h.run(wf(select("album:A"), SEEN))
    h.backend.add_album({"album": "Mine", RUN_MARKER: run.id, "items": [{"title": "t"}]})
    await h.engine.execute(run)
    assert lanes(h, run) == {"Artist - A": ("done", None)}
    assert h.logs(run)[-1] == "seen: A"
    started = data(h, run, "lane.started")
    assert [d["label"] for d in started] == ["Artist - A"]


async def test_IN_PLACE_3_selected_lane_waits_in_review_and_resumes(
    h: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.engine import test_lanes

    monkeypatch.setattr(test_lanes, "ALL", [*ALL, LibrarySelectStep()])
    library(h, "A", "B")
    src = wf(select(), "{id: hold, uses: test.hold, with: {albums: [B]}}", SEEN)
    run = h.run(src)
    await h.engine.execute(run)
    assert run.state is RunState.waiting_review
    assert lanes(h, run)["Artist - B"] == ("waiting", "seen")
    assert h.logs(run)[-1] == "seen: A"
    h.engine.resolve_hold(run.id, "hold-B")
    final = await resume(h, run, src)
    assert final.state is RunState.succeeded
    assert h.logs(final)[-1] == "seen: B"


async def test_IN_PLACE_6_nothing_selected_ends_succeeded(h: Harness) -> None:
    library(h, "A")
    run = h.run(wf(select("album:Nope"), SEEN))
    await h.engine.execute(run)
    assert run.state is RunState.succeeded
    assert "nothing to do: no album matches" in h.logs(run)
    assert lanes(h, run) == {}


async def test_IN_PLACE_4_albums_held_by_another_run_are_busy(h: Harness) -> None:
    ids = library(h, "A", "B", "C")
    h.engine.lanes.save("01OTHERRUN", [Lane(ids["A"], "Artist - A", "waiting", "x")])
    run = h.run(wf(select(limit=2), SEEN))
    await h.engine.execute(run)
    assert h.logs(run)[-1] == "seen: B,C"
    assert run.steps[0].outputs["busy"] == 1
    assert "busy: Artist - A (run 01OTHERRUN)" in h.logs(run)


@pytest.mark.parametrize(
    ("steps", "problem"),
    [
        ((select(), select()), "only one 'library.select'"),
        ((select(), "{id: imp, uses: test.import, with: {path: /in}}"), "imports albums"),
        ((select(limit=5, all="true"),), "either limit or all"),
        ((select(limit=0),), "limit must be 1 to 10000"),
        ((select(limit="lots"),), "whole number"),
        ((select(order="added"),), "order"),
    ],
)
def test_IN_PLACE_5_validation(h: Harness, steps: tuple[str, ...], problem: str) -> None:
    with pytest.raises(RunValidationError, match=problem):
        h.run(wf(*steps))


def test_IN_PLACE_7_started_by_hand_only(h: Harness) -> None:
    src = "name: lanes\non:\n  schedule: '@daily'\nsteps:\n  - " + select() + "\n"
    with pytest.raises(RunValidationError, match="started by hand only"):
        h.run(src)


def test_IN_PLACE_2_limit_may_come_from_a_variable(h: Harness) -> None:
    src = "name: lanes\nvars:\n  n: {default: '3'}\nsteps:\n  - " + select(limit="'{{ vars.n }}'")
    h.run(src + "\n")  # valid; the number is checked when the step runs


async def test_IN_PLACE_6_batches_by_query_continue_where_the_last_stopped(h: Harness) -> None:
    library(h, "A", "B", "C")
    src = wf(
        select("^rf_tidied::.", limit=2),
        "{id: done, uses: test.propose, apply: auto, with: {set: {rf_tidied: 'yes'}}}",
        SEEN,
    )
    first = h.run(src)
    await h.engine.execute(first)
    assert h.logs(first)[-1] == "seen: A,B"
    second = h.run(src)
    await h.engine.execute(second)
    assert h.logs(second)[-1] == "seen: C"
    third = h.run(src)
    await h.engine.execute(third)
    assert third.state is RunState.succeeded
    assert third.steps[0].outputs["selected"] == 0


async def test_IN_PLACE_6a_skip_seen_leaves_out_albums_an_earlier_run_had(h: Harness) -> None:
    ids = library(h, "A", "B", "C")
    h.engine.lanes.save("01REJECTED", [Lane(ids["A"], "Artist - A", "failed", None)])
    h.engine.lanes.save("01CANCELLED", [Lane(ids["B"], "Artist - B", "cancelled", None)])
    run = h.run(wf(select(limit=2, skip_seen="true"), SEEN))
    await h.engine.execute(run)
    assert h.logs(run)[-1] == "seen: B,C"  # A was had before; B's run was cancelled
    assert run.steps[0].outputs["seen"] == 1
    plain = h.run(wf(select(limit=1), SEEN))
    await h.engine.execute(plain)
    assert h.logs(plain)[-1] == "seen: A"  # off by default
