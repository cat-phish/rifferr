"""F-LANE-RETRY: retry a failed album from the step it failed at (worker and supervisor)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from rifferr.appdb import AppLanes
from rifferr.trust import workflow_hash
from rifferr.worker.gates import RetryError
from tests.worker.conftest import wf
from tests.worker.test_gates import RUN, Harness, serving


@pytest.fixture
async def h(tmp_path: Path) -> AsyncIterator[Harness]:
    harness = Harness(tmp_path)
    async with serving(harness):
        yield harness
    harness.db.close()


def flaky_wf(fail_list: Path, *extra: str) -> str:
    return wf(
        "{id: first, uses: test.per-album}",
        f"{{id: flaky, uses: test.flaky, with: {{fail_list: '{fail_list}'}}}}",
        "{id: after, uses: test.per-album}",
        *extra,
    )


def lanes(h: Harness) -> dict[str, tuple[str, str | None]]:
    return {lane.label: (lane.state, lane.position) for lane in AppLanes(h.db).load(RUN).values()}


def key(h: Harness, label: str) -> str:
    return next(lane.key for lane in AppLanes(h.db).load(RUN).values() if lane.label == label)


async def failed_run(h: Harness, fail_list: Path, source: str | None = None) -> None:
    fail_list.write_text("A\n")
    h.album("A")
    h.album("B")
    h.submit(source or flaky_wf(fail_list))
    await h.until(lambda: h.state() == "failed")


async def test_LANE_RETRY_1_retry_runs_only_that_album_from_its_failed_step(
    h: Harness, tmp_path: Path
) -> None:
    fail_list = tmp_path / "broken.txt"
    await failed_run(h, fail_list)
    assert {k: v[0] for k, v in lanes(h).items()} == {"A": "failed", "B": "done"}
    fail_list.write_text("")  # the cause is fixed
    steps = await h.supervisor.retry(RUN, [key(h, "A")], by="ui", note="disk freed")
    assert steps == ["flaky"]
    await h.until(lambda: h.state() == "succeeded")
    assert {k: v[0] for k, v in lanes(h).items()} == {"A": "done", "B": "done"}
    logs = h.logs()
    assert logs.count("processed B") == 2  # first and after, once each: B ran nothing again
    assert logs.count("processed A") == 2
    assert "flaky ok A" in logs
    assert "A: retried from flaky" in logs
    (retried,) = h.events("run.lane.retried")
    assert retried.step_id == "flaky"
    assert retried.data["album"] == key(h, "A")
    assert retried.data["error"] == "A is broken"
    assert retried.data["workflow"] == "stored"
    assert retried.data["decided_by"] == "ui"
    assert retried.data["note"] == "disk freed"
    job = h.db.job_for_run(RUN)
    assert job is not None
    assert job.error is None
    assert job.finished_at is not None


async def test_LANE_RETRY_1_only_failed_lanes_of_finished_runs(h: Harness, tmp_path: Path) -> None:
    fail_list = tmp_path / "broken.txt"
    await failed_run(h, fail_list)
    with pytest.raises(RetryError, match="done, not failed"):
        await h.supervisor.retry(RUN, [key(h, "B")])
    with pytest.raises(KeyError):
        await h.supervisor.retry(RUN, ["nope"])
    with pytest.raises(KeyError):
        await h.supervisor.retry("01NORUN0000000000000000000", [key(h, "A")])
    h.db._conn.execute(  # pyright: ignore[reportPrivateUsage]
        "UPDATE jobs SET state = 'cancelled' WHERE run_id = ?", (RUN,)
    )
    with pytest.raises(RetryError, match="is cancelled, not finished"):
        await h.supervisor.retry(RUN, [key(h, "A")])
    assert lanes(h)["A"] == ("failed", None)  # left as it was


async def test_LANE_RETRY_3_fails_again_with_a_new_pass_and_the_run_finishes_again(
    h: Harness, tmp_path: Path
) -> None:
    fail_list = tmp_path / "broken.txt"
    await failed_run(h, fail_list)
    await h.supervisor.retry(RUN, [key(h, "A")])
    await h.until(lambda: len(h.events("run.finished")) == 2)
    assert h.state() == "failed"
    assert lanes(h)["A"] == ("failed", None)
    flaky = [e for e in h.events("run.step.finished") if e.step_id == "flaky"]
    assert [e.data["pass"] for e in flaky] == [1, 2]
    assert flaky[-1].data["lanes"] == 1
    last = h.events("run.finished")[-1]
    assert last.data["status"] == "failed"
    assert last.data["retried"] == [key(h, "A")]
    # Fixed now: a second retry succeeds and the run ends succeeded.
    fail_list.write_text("")
    await h.supervisor.retry(RUN, [key(h, "A")])
    await h.until(lambda: h.state() == "succeeded")
    assert len(h.events("run.lane.retried")) == 2


async def test_LANE_RETRY_2_trust_is_decided_again(h: Harness, tmp_path: Path) -> None:
    fail_list = tmp_path / "broken.txt"
    source = flaky_wf(fail_list)
    await failed_run(h, fail_list, source)
    assert h.db.job_for_run(RUN).payload.get("trusted") is not True  # type: ignore[union-attr]
    h.db.trust(workflow_hash(source), "wf.yaml", "test", "main")
    fail_list.write_text("")
    await h.supervisor.retry(RUN, [key(h, "A")])
    job = h.db.job_for_run(RUN)
    assert job is not None
    assert job.payload["trusted"] is True
    assert job.payload["source"] == source
    await h.until(lambda: h.state() == "succeeded")


async def test_LANE_RETRY_2a_current_workflow_becomes_the_runs_text(
    h: Harness, tmp_path: Path
) -> None:
    fail_list = tmp_path / "broken.txt"
    source = flaky_wf(fail_list)
    await failed_run(h, fail_list, source)
    fixed = flaky_wf(fail_list, "{id: extra, uses: test.echo, with: {message: added}}")
    fail_list.write_text("")
    await h.supervisor.retry(RUN, [key(h, "A")], current=(fixed, {}))
    await h.until(lambda: h.state() == "succeeded")
    job = h.db.job_for_run(RUN)
    assert job is not None
    assert job.payload["source"] == fixed
    assert job.workflow_hash == workflow_hash(fixed)
    assert "added" in h.logs()
    (retried,) = h.events("run.lane.retried")
    assert retried.data["workflow"] == "current"
    assert retried.data["new_hash"] == workflow_hash(fixed)
    assert retried.data["old_hash"] != retried.data["new_hash"]
