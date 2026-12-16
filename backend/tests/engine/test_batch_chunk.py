"""F-BATCH-STEPS BATCH-STEPS-6 and -12 to -16: one chunk of a batch step across runs."""

from __future__ import annotations

import textwrap
from collections.abc import Iterator

import pytest

from rifferr.core.profile import Redactor
from rifferr.core.workflow import load_workflow
from rifferr.engine import Run, StepTypeRegistry
from rifferr.engine.batch import InMemoryParks, Parked
from rifferr.engine.batch_run import BatchEngine, Chunk
from tests.engine.conftest import Harness
from tests.engine.steps import ALL, BatchSeenStep
from tests.engine.test_lanes import SEEN, album, lanes, resume, wf


@pytest.fixture(autouse=True)
def _calls() -> Iterator[None]:
    BatchSeenStep.calls.clear()
    yield
    BatchSeenStep.calls.clear()


def source(batch: str = "{}", uses: str = "test.batch", **with_: str) -> str:
    args = ", ".join(f"{k}: {v}" for k, v in with_.items())
    return wf(f"{{id: rg, uses: {uses}, batch: {batch}, with: {{{args}}}}}", SEEN)


async def parked(h: Harness, src: str, *names: str, trusted: bool = True) -> Run:
    """A run whose albums ``names`` are parked at ``rg``."""
    text = textwrap.dedent(src)
    workflow, doc = load_workflow(text, "wf.yaml")
    run = h.engine.create_run(
        workflow,
        text.encode(),
        profile_name="main",
        profile_vars={},
        backend=h.backend,
        doc=doc,
        redactor=Redactor([]),
        trusted=trusted,
    )
    for name in names:
        album(h, run, name)
    await h.engine.execute(run)
    return run


def parks(h: Harness) -> list[Parked]:
    store = h.engine.parks
    assert isinstance(store, InMemoryParks)
    return sorted(store.by_lane.values(), key=lambda p: p.parked_at)


async def run_chunk(h: Harness, runs: list[tuple[Run, str]], number: int = 1) -> list[str]:
    """What the worker does for a ``batch`` job: the runs on a fresh engine, then the
    chunk of every lane parked so far."""
    ids = iter([run.id for run, _ in runs])
    engine = BatchEngine(
        StepTypeRegistry(ALL),
        h.sink,
        clock=h.clock,
        new_id=lambda: next(ids),
        journal=h.engine.journal,
        changesets=h.engine.changesets,
        gates=h.engine.gates,
        lanes=h.engine.lanes,
    )
    for run, src in runs:
        text = textwrap.dedent(src)
        workflow, doc = load_workflow(text, "wf.yaml")
        again = engine.create_run(
            workflow,
            text.encode(),
            profile_name="main",
            profile_vars={},
            backend=h.backend,
            doc=doc,
            redactor=Redactor([]),
            trusted=run.trusted,
            last_seq=run.last_seq,
        )
        engine.restore_steps(again, {r.id: r for r in run.steps if r.passes})
        run.last_seq = again.last_seq
    first = parks(h)[0]
    chunk = Chunk(
        id="01BATCH",
        number=number,
        step_id="rg",
        params=first.params,
        query=first.query,
        lanes=tuple((p.run_id, p.key) for p in parks(h)),
    )
    out = await engine.run_chunk(chunk)
    for run, _ in runs:
        run.last_seq = engine.runs[run.id].last_seq
    return out


def logs(h: Harness, run: Run) -> list[tuple[str, str | None, str | None]]:
    return [
        (str(e.data["line"]), e.data.get("target"), e.data.get("batch"))
        for e in h.events(run)
        if e.type == "run.step.log" and e.step_id == "rg"
    ]


def finished(h: Harness, run: Run) -> list[dict[str, object]]:
    return [
        dict(e.data) for e in h.events(run) if e.type == "run.step.finished" and e.step_id == "rg"
    ]


async def test_BATCH_STEPS_6_resolved_params_group_lanes(h: Harness) -> None:
    src = source(label="'{{ vars.tag }}'").replace("name: lanes", "name: lanes\nvars: {tag: {}}")
    for tag in ("x", "x", "y"):
        text = textwrap.dedent(src)
        workflow, doc = load_workflow(text, "wf.yaml")
        run = h.engine.create_run(
            workflow,
            text.encode(),
            profile_name="main",
            profile_vars={},
            backend=h.backend,
            doc=doc,
            redactor=Redactor([]),
            run_vars={"tag": tag},
        )
        album(h, run, tag)
        await h.engine.execute(run)
    hashes = [p.params_hash for p in parks(h)]
    assert hashes[0] == hashes[1] != hashes[2]
    assert [p.params["label"] for p in parks(h)] == ["x", "x", "y"]
    assert all((p.workflow, p.step_id, p.profile) == ("lanes", "rg", "main") for p in parks(h))


async def test_BATCH_STEPS_12_one_call_for_albums_of_two_runs(h: Harness) -> None:
    src = source()
    one = await parked(h, src, "A", "B")
    two = await parked(h, src, "C")
    runs = await run_chunk(h, [(one, src), (two, src)])
    assert runs == [one.id, two.id]
    (call,) = BatchSeenStep.calls
    assert call.run_ids == (one.id, two.id)
    assert call.run_id is None
    assert call.album_ids is not None
    assert len(call.album_ids) == 3


async def test_BATCH_STEPS_13_failed_chunk_runs_each_album_alone(h: Harness) -> None:
    src = source(fail_on="B")
    one = await parked(h, src, "A", "B")
    two = await parked(h, src, "C")
    await run_chunk(h, [(one, src), (two, src)])
    assert len(BatchSeenStep.calls) == 4  # the chunk, then A, B and C alone
    assert [c.album_ids is not None and len(c.album_ids) for c in BatchSeenStep.calls] == [
        3,
        1,
        1,
        1,
    ]
    assert lanes(h, one) == {"Artist - A": ("active", "seen"), "Artist - B": ("failed", None)}
    assert lanes(h, two) == {"Artist - C": ("active", "seen")}
    assert [f["status"] for f in finished(h, one)] == ["failed"]
    assert [f["status"] for f in finished(h, two)] == ["succeeded"]


async def test_BATCH_STEPS_13_single_album_chunk_is_not_run_again(h: Harness) -> None:
    src = source(fail_on="A")
    run = await parked(h, src, "A")
    await run_chunk(h, [(run, src)])
    assert len(BatchSeenStep.calls) == 1
    assert lanes(h, run) == {"Artist - A": ("failed", None)}
    assert finished(h, run)[0]["error"] == "failed on A"


async def test_BATCH_STEPS_14_each_run_records_its_own_pass(h: Harness) -> None:
    src = source(label="L")
    one = await parked(h, src, "A", "B")
    two = await parked(h, src, "C")
    await run_chunk(h, [(one, src), (two, src)])
    info = {"id": "01BATCH", "chunk": 1, "albums": 3, "runs": 2}
    for run, count in ((one, 2), (two, 1)):
        started = [e.data for e in h.events(run) if e.type == "run.step.started"]
        assert started[-1] == {"uses": "test.batch", "pass": 1, "lanes": count, "batch": info}
        (done,) = finished(h, run)
        assert done["outputs"] == {"albums": count}
        assert done["batch"] == info
    # The command's own line goes to both runs, marked; album lines only to their run.
    assert logs(h, one)[0] == ("batch: A,B,C", None, "01BATCH")
    assert logs(h, two)[0] == ("batch: A,B,C", None, "01BATCH")
    assert [line for line, target, _ in logs(h, one) if target] == ["A: done", "B: done"]
    assert [line for line, target, _ in logs(h, two) if target] == ["C: done"]
    assert len(h.engine.journal.for_run(one.id)) == 2
    assert len(h.engine.journal.for_run(two.id)) == 1


async def test_BATCH_STEPS_15_lanes_move_on_and_the_run_resumes(h: Harness) -> None:
    src = source()
    run = await parked(h, src, "A", "B")
    await run_chunk(h, [(run, src)])
    assert lanes(h, run) == {"Artist - A": ("active", "seen"), "Artist - B": ("active", "seen")}
    assert all(not lane.holds for lane in h.engine.lanes.load(run.id).values())
    again = await resume(h, run, src)
    assert again.state.value == "succeeded"
    assert h.logs(again)[-1] == "seen: A,B"


async def test_BATCH_STEPS_16_gone_album_leaves_the_chunk(h: Harness) -> None:
    src = source()
    run = await parked(h, src, "A", "B")
    gone = parks(h)[0].key
    h.backend.remove_album(gone)
    await run_chunk(h, [(run, src)])
    (call,) = BatchSeenStep.calls
    assert call.album_ids is not None
    assert gone not in call.album_ids
    states = {lane.key: lane.state for lane in h.engine.lanes.load(run.id).values()}
    assert states[gone] == "gone"


async def test_BATCH_STEPS_untrusted_run_fails_its_lanes_only(h: Harness) -> None:
    src = source()
    trusted = await parked(h, src, "A")
    untrusted = await parked(h, src, "B", trusted=False)
    await run_chunk(h, [(trusted, src), (untrusted, src)])
    (call,) = BatchSeenStep.calls
    assert call.run_ids == (trusted.id,)
    assert lanes(h, untrusted) == {"Artist - B": ("failed", None)}
    (done,) = finished(h, untrusted)
    assert done["refused"] is True
    assert lanes(h, trusted) == {"Artist - A": ("active", "seen")}


async def test_BATCH_STEPS_12_a_step_that_is_not_shared_runs_once_per_run(h: Harness) -> None:
    src = source(uses="test.batch-each")
    one = await parked(h, src, "A", "B")
    two = await parked(h, src, "C")
    await run_chunk(h, [(one, src), (two, src)])
    assert [(c.run_id, c.run_ids) for c in BatchSeenStep.calls] == [(one.id, None), (two.id, None)]
    assert [f["outputs"] for f in finished(h, one) + finished(h, two)] == [
        {"albums": 2},
        {"albums": 1},
    ]
    assert logs(h, one)[0] == ("batch: A,B", None, None)  # its own call: not marked
