"""F-BATCH-STEPS BATCH-STEPS-6 and -12 to -16: one chunk of a batch step across runs."""

from __future__ import annotations

import textwrap
from collections.abc import Iterator
from pathlib import Path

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


@pytest.mark.parametrize("order", [("auto", "review"), ("review", "auto")])
async def test_BATCH_STEPS_14_shared_chunk_honors_each_runs_apply_policy(
    h: Harness, order: tuple[str, str]
) -> None:
    first_apply, second_apply = order
    src_first = wf(
        f"{{id: rg, uses: test.batch, apply: {first_apply}, batch: {{}},"
        " with: {label: L, apply_now: false}}",
        SEEN,
    )
    src_second = wf(
        f"{{id: rg, uses: test.batch, apply: {second_apply}, batch: {{}},"
        " with: {label: L, apply_now: false}}",
        SEEN,
    )
    one = await parked(h, src_first, "A")
    two = await parked(h, src_second, "B")
    await run_chunk(h, [(one, src_first), (two, src_second)])
    expected = {
        "auto": ("active", "seen"),
        "review": ("waiting", "seen"),
    }
    assert lanes(h, one) == {"Artist - A": expected[first_apply]}
    assert lanes(h, two) == {"Artist - B": expected[second_apply]}


@pytest.mark.parametrize("order", [("continue", "stop"), ("stop", "continue")])
async def test_BATCH_STEPS_13_shared_chunk_honors_each_runs_on_error_policy(
    h: Harness, order: tuple[str, str]
) -> None:
    first_err, second_err = order
    src_first = wf(
        f"{{id: rg, uses: test.batch, on_error: {first_err}, batch: {{}}, with: {{fail_on: X}}}}",
        SEEN,
    )
    src_second = wf(
        f"{{id: rg, uses: test.batch, on_error: {second_err}, batch: {{}}, with: {{fail_on: X}}}}",
        SEEN,
    )
    one = await parked(h, src_first, "X")
    two = await parked(h, src_second, "X")
    await run_chunk(h, [(one, src_first), (two, src_second)])
    expected = {
        "continue": ("active", "seen"),
        "stop": ("failed", None),
    }
    assert lanes(h, one) == {"Artist - X": expected[first_err]}
    assert lanes(h, two) == {"Artist - X": expected[second_err]}


async def test_IN_PLACE_3_batch_shell_runs_on_albums_with_older_run_marker(
    h: Harness, tmp_path: Path
) -> None:
    """In-place runs keep their original rifferr_run marker (IN-PLACE-3); a batched
    non-shared step (shell) must still match those albums by album_ids."""
    import sys

    from rifferr.backends.base import RUN_MARKER
    from rifferr.steps.library_select import LibrarySelectStep
    from rifferr.steps.shell import ShellStep

    registry = StepTypeRegistry([*ALL, LibrarySelectStep(), ShellStep()])
    h.engine.registry = registry
    dir_a, dir_b = tmp_path / "OldA", tmp_path / "OldB"
    dir_a.mkdir()
    dir_b.mkdir()
    h.backend.add_album(
        {
            "album": "OldA",
            "albumartist": "Artist",
            "path": str(dir_a),
            RUN_MARKER: "01OLD",
            "items": [{"title": "t", "path": str(dir_a / "1.flac")}],
        }
    )
    h.backend.add_album(
        {
            "album": "OldB",
            "albumartist": "Artist",
            "path": str(dir_b),
            RUN_MARKER: "01OLD",
            "items": [{"title": "t", "path": str(dir_b / "1.flac")}],
        }
    )
    cmd = f"['{sys.executable}', '-c', 'import sys; print(sys.argv[1])', '$album']"
    src = wf(
        "{id: select, uses: library.select, with: {query: ''}}",
        f"{{id: rg, uses: shell, batch: {{}}, with: {{run: {cmd}}}}}",
        SEEN,
    )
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
        trusted=True,
    )
    await h.engine.execute(run)
    ids = iter([run.id])
    engine = BatchEngine(
        registry,
        h.sink,
        clock=h.clock,
        new_id=lambda: next(ids),
        journal=h.engine.journal,
        changesets=h.engine.changesets,
        gates=h.engine.gates,
        lanes=h.engine.lanes,
    )
    again = engine.create_run(
        workflow,
        text.encode(),
        profile_name="main",
        profile_vars={},
        backend=h.backend,
        doc=doc,
        redactor=Redactor([]),
        trusted=True,
        last_seq=run.last_seq,
    )
    engine.restore_steps(again, {r.id: r for r in run.steps if r.passes})
    first = parks(h)[0]
    chunk = Chunk(
        id="01BATCH",
        number=1,
        step_id="rg",
        params=first.params,
        query=first.query,
        lanes=tuple((p.run_id, p.key) for p in parks(h)),
    )
    await engine.run_chunk(chunk)
    lines = [line for line, _, _ in logs(h, run)]
    assert "OldA" in lines
    assert "OldB" in lines
    assert "nothing to do" not in lines


async def test_IN_PLACE_8_batch_beets_command_and_retry_match_albums_with_older_run_marker(
    h: Harness,
) -> None:
    """In-place runs running beets.command in a batch (both shared call and per-album
    failed-chunk retry) must omit run markers and succeed using album_ids."""
    import sys

    from rifferr.backends.base import RUN_MARKER
    from rifferr.core.selection import Selection
    from rifferr.steps.beets_command import BeetsCommandStep
    from rifferr.steps.library_select import LibrarySelectStep

    registry = StepTypeRegistry([*ALL, LibrarySelectStep(), BeetsCommandStep()])
    h.engine.registry = registry
    a_id = h.backend.add_album(
        {"album": "OldA", "albumartist": "Artist", RUN_MARKER: "01OLD", "items": [{"title": "t"}]}
    ).id
    b_id = h.backend.add_album(
        {"album": "OldB", "albumartist": "Artist", RUN_MARKER: "01OLD", "items": [{"title": "t"}]}
    ).id
    seen_selections: list[Selection] = []

    def cli_command(subcommand: str, args: list[str], selection: Selection) -> list[str]:
        seen_selections.append(selection)
        # Fail the multi-album shared call and OldB's individual retry; succeed on OldA.
        ids = selection.album_ids or ()
        if len(ids) > 1 or b_id in ids:
            return [sys.executable, "-c", "import sys; sys.exit(1)"]
        return [sys.executable, "-c", "print('ok')"]

    h.backend.cli_command = cli_command  # type: ignore[method-assign]
    src = wf(
        "{id: select, uses: library.select, with: {query: ''}}",
        "{id: rg, uses: beets.command, batch: {}, with: {command: replaygain, args: [-a]}}",
        SEEN,
    )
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
        trusted=True,
    )
    await h.engine.execute(run)
    ids = iter([run.id])
    engine = BatchEngine(
        registry,
        h.sink,
        clock=h.clock,
        new_id=lambda: next(ids),
        journal=h.engine.journal,
        changesets=h.engine.changesets,
        gates=h.engine.gates,
        lanes=h.engine.lanes,
    )
    again = engine.create_run(
        workflow,
        text.encode(),
        profile_name="main",
        profile_vars={},
        backend=h.backend,
        doc=doc,
        redactor=Redactor([]),
        trusted=True,
        last_seq=run.last_seq,
    )
    engine.restore_steps(again, {r.id: r for r in run.steps if r.passes})
    first = parks(h)[0]
    chunk = Chunk(
        id="01BATCH",
        number=1,
        step_id="rg",
        params=first.params,
        query=first.query,
        lanes=tuple((p.run_id, p.key) for p in parks(h)),
    )
    await engine.run_chunk(chunk)
    # 1 shared call + 2 per-album retries; all omit run markers and carry album_ids.
    assert len(seen_selections) == 3
    assert all(s.runs is None for s in seen_selections)
    assert lanes(h, run) == {"Artist - OldA": ("active", "seen"), "Artist - OldB": ("failed", None)}
    assert a_id in (seen_selections[0].album_ids or ())
