"""F-BATCH-STEPS BATCH-STEPS-1 to -4: declaring a batch step and parking lanes at it."""

from __future__ import annotations

import textwrap
from pathlib import Path

import pytest

from rifferr.core.workflow import load_workflow, validate
from rifferr.core.workflow.errors import WorkflowLoadError
from rifferr.engine import RunState
from rifferr.engine.batch import default_chunk
from rifferr.steps.registry import load_step_types
from tests.engine.conftest import Harness
from tests.engine.test_lanes import SEEN, album, data, lanes, wf


def problems(*steps: str) -> list[str]:
    """Validation errors, including those found while loading (unknown or bad keys)."""
    src = "name: b\nsteps:\n" + "".join(f"  - {s}\n" for s in steps)
    try:
        workflow, doc = load_workflow(textwrap.dedent(src), "wf.yaml")
    except WorkflowLoadError as exc:
        return [str(exc)]
    return [str(e) for e in validate(workflow, load_step_types(), doc=doc)]


RG = "{id: rg, uses: beets.command, batch: %s, with: {command: replaygain, args: [-a]}}"


def test_BATCH_STEPS_1_batch_defaults_and_keys() -> None:
    assert problems(RG % "{}") == []
    assert problems(RG % "{idle_after: 0s, chunk: 3}") == []
    workflow, _ = load_workflow("name: b\nsteps:\n  - " + RG % "{}" + "\n", "wf.yaml")
    batch = workflow.steps[0].batch
    assert batch is not None
    assert batch.idle_after == "5m"
    assert batch.idle_seconds == 300
    assert batch.chunk is None
    assert default_chunk() >= 1


@pytest.mark.parametrize(
    ("batch", "message"),
    [
        ("{every: 3}", "every"),
        ("{idle_after: -1s}", "idle_after"),
        ("{idle_after: soon}", "idle_after"),
        ("{chunk: 0}", "chunk"),
    ],
)
def test_BATCH_STEPS_1_bad_batch_keys_are_errors(batch: str, message: str) -> None:
    errs = problems(RG % batch)
    assert len(errs) == 1
    assert "batch" in errs[0]
    assert message in errs[0]


def test_BATCH_STEPS_2_only_batchable_types_take_batch() -> None:
    assert problems("{id: s, uses: shell, batch: {}, with: {run: [ls]}}") == []
    for bad in (
        "{id: s, uses: shell, batch: {}, with: {run: [ls], per: run}}",
        "{id: s, uses: shell, batch: {}, with: {run: [ls], per: item}}",
        "{id: s, uses: shell, batch: {}, with: {run: [ls], emits: changes}}",
        "{id: s, uses: tags.choose, batch: {}, with: {custom: [genre]}}",
    ):
        (err,) = problems(bad)
        assert "steps[0].batch" in err
        assert "can't be a batch step" in err
        assert "'s'" in err


def test_BATCH_STEPS_2_a_run_level_step_is_never_batchable() -> None:
    from rifferr.engine.batch import is_batchable

    class RunLevel:
        batchable = True
        run_level = True

    assert not is_batchable(RunLevel(), {})


BATCH = "{id: rg, uses: test.batch, batch: {}}"


async def test_BATCH_STEPS_3_matching_lanes_park_the_others_go_on(h: Harness) -> None:
    step = "{id: rg, uses: test.batch, when: 'album:A', batch: {}}"
    run = h.run(wf(step, SEEN))
    for name in ("A", "B"):
        album(h, run, name)
    await h.engine.execute(run)
    assert lanes(h, run) == {"Artist - A": ("waiting", "rg"), "Artist - B": ("done", None)}
    assert h.logs(run) == ["seen: B"]  # the batch step itself didn't run
    stored = h.engine.lanes.load(run.id)
    parked = next(lane for lane in stored.values() if lane.label == "Artist - A")
    assert [(hold.kind, hold.ref) for hold in parked.holds] == [("batch", "lanes:rg")]
    waiting = [d for d in data(h, run, "lane.waiting")]
    assert waiting[0]["holds"] == [{"kind": "batch", "ref": "lanes:rg"}]
    skipped = next(lane for lane in stored.values() if lane.label == "Artist - B")
    assert skipped.steps["rg"] == "skipped"


async def test_BATCH_STEPS_4_only_parked_lanes_left_is_waiting_batch(h: Harness) -> None:
    run = h.run(wf(BATCH, SEEN))
    album(h, run, "A")
    await h.engine.execute(run)
    assert run.state is RunState.waiting_batch
    (event,) = data(h, run, "run.waiting_batch")
    assert (event["changesets"], event["gates"], event["lanes"]) == ([], [], [run_lane(h, run)])
    assert data(h, run, "run.waiting_review") == []
    run.transition(RunState.queued)  # a resume (LANES-8)


async def test_BATCH_STEPS_4_any_other_hold_is_waiting_review(h: Harness) -> None:
    hold = "{id: hold, uses: test.hold, with: {albums: [B]}}"
    run = h.run(wf(hold, BATCH))
    for name in ("A", "B"):
        album(h, run, name)
    await h.engine.execute(run)
    assert lanes(h, run) == {"Artist - A": ("waiting", "rg"), "Artist - B": ("waiting", "rg")}
    assert run.state is RunState.waiting_review
    assert data(h, run, "run.waiting_batch") == []


def test_BATCH_STEPS_4_waiting_batch_goes_to_queued_or_cancelled() -> None:
    from datetime import UTC, datetime

    from rifferr.engine.run import InvalidTransitionError, Run

    def running() -> Run:
        now = datetime.now(UTC)
        return Run("r", "w", "h", "p", now, [], {}, state=RunState.running)

    for target in (RunState.queued, RunState.cancelled):
        run = running()
        run.transition(RunState.waiting_batch)
        run.transition(target)
    run = running()
    run.transition(RunState.waiting_batch)
    with pytest.raises(InvalidTransitionError):
        run.transition(RunState.succeeded)


def run_lane(h: Harness, run: object) -> str:
    (key,) = h.engine.lanes.load(run.id)  # type: ignore[attr-defined]
    return key


def test_BATCH_STEPS_20_reference_replaygain_is_a_batch_before_the_move() -> None:
    path = Path(__file__).parents[3] / "examples" / "workflows" / "main.yaml"
    workflow, _ = load_workflow(path.read_text(), str(path))
    ids = [s.id for s in workflow.steps]
    assert ids.index("replaygain") + 1 == ids.index("final-write") == ids.index("final-move") - 1
    step = workflow.steps[ids.index("replaygain")]
    assert step.batch is not None
    assert step.batch.model_dump(exclude_unset=True) == {}


async def test_BATCH_STEPS_1_called_workflow_preserves_batch_and_parks(h: Harness) -> None:
    """A batch step inside a called workflow must keep its batch config after expansion
    and park its lanes instead of running immediately."""
    from rifferr.core.profile import Redactor
    from rifferr.core.workflow import resolve_calls, stored_reader
    from rifferr.engine import StepTypeRegistry
    from rifferr.engine.batch import InMemoryParks
    from rifferr.steps.workflow_call import WorkflowCallStep
    from tests.engine.steps import ALL

    h.engine.registry = StepTypeRegistry([*ALL, WorkflowCallStep()])

    parent_src = (
        "name: parent\nsteps:\n  - {id: sub, uses: workflow, with: {workflow: child.yaml}}\n"
    )
    child_src = (
        "name: child\nsteps:\n  - {id: rg, uses: test.batch, batch: {chunk: 2, idle_after: 15s}}\n"
    )
    wf_parent, doc = load_workflow(parent_src, "parent.yaml")
    calls = resolve_calls(wf_parent, doc, stored_reader({"child.yaml": child_src}))
    run = h.engine.create_run(
        wf_parent,
        parent_src.encode(),
        profile_name="main",
        profile_vars={},
        backend=h.backend,
        doc=doc,
        redactor=Redactor([]),
        trusted=True,
        calls=calls,
    )
    album(h, run, "A")
    await h.engine.execute(run)
    assert run.state is RunState.waiting_batch
    store = h.engine.parks
    assert isinstance(store, InMemoryParks)
    (p,) = store.by_lane.values()
    assert p.step_id == "sub/rg"
