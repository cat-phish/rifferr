"""F-LANE-RETRY: the retry routes and the Pipeline's retry fields."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from rifferr.appdb import AppLanes
from rifferr.engine import Event, Lane
from rifferr.trust import workflow_hash
from tests.api.conftest import Api
from tests.worker.conftest import wf

PER = wf(
    "{id: a, uses: test.echo, with: {message: hi}}",
    "{id: p, uses: test.per-album}",
)
FAILED_AT_P = {"a": "succeeded", "p": "failed"}
FAILED_AT_A = {"a": "failed"}


def finished_run(
    api: Api, lane: Lane, *, input: str | None = None, state: str = "failed", source: str = PER
) -> str:
    db = api.state.db
    run = db.submit(
        "main",
        {"source": source, "vars": {}},
        workflow="tagging",
        workflow_hash=workflow_hash(source),
        input=input,
    ).run
    AppLanes(db).save(run, [lane])
    db._conn.execute(  # pyright: ignore[reportPrivateUsage]
        "UPDATE jobs SET state = ? WHERE run_id = ?", (state, run)
    )
    step = next(s for s, status in reversed(lane.steps.items()) if status == "failed")
    db.append_event(
        Event(
            seq=1,
            ts=datetime.now(UTC),
            run_id=run,
            type="run.step.finished",
            step_id=step,
            data={
                "status": "failed",
                "failed_targets": [{"target": lane.key, "message": f"{lane.label} broke"}],
            },
        )
    )
    return run


async def pipeline(api: Api) -> list[dict[str, object]]:
    r = await api.client.get("/api/pipeline", params={"profile": "main", "workflow": "tagging"})
    return r.json()["failed"]


async def test_LANE_RETRY_5_pipeline_says_which_failures_can_be_retried(
    api: Api, tmp_path: Path
) -> None:
    api.add_workflow("tagging", PER)
    inbox = tmp_path / "in-A"
    inbox.mkdir()
    retryable = finished_run(api, Lane("album-1", "X - One", "failed", None, steps=FAILED_AT_P))
    run_level = finished_run(
        api, Lane("album-2", "X - Two", "failed", None, steps=FAILED_AT_A), input=str(inbox)
    )
    rows = {row["run_id"]: row for row in await pipeline(api)}
    assert rows[retryable]["retryable"] is True
    assert rows[retryable]["reason"] is None
    assert rows[retryable]["error"] == "X - One broke"
    assert rows[run_level]["retryable"] is False
    assert "runs once for the whole run" in str(rows[run_level]["reason"])
    assert rows[run_level]["import_input"] == str(inbox)
    r = await api.client.post(f"/api/runs/{run_level}/lanes/album-2/retry", json={})
    assert r.status_code == 409
    assert "import the input again" in r.json()["error"]["message"]


async def test_LANE_RETRY_4_route_records_the_retry_and_queues_the_run(api: Api) -> None:
    api.add_workflow("tagging", PER)
    run = finished_run(api, Lane("album-1", "X - One", "failed", None, steps=FAILED_AT_P))
    assert (await api.client.post(f"/api/runs/{run}/lanes/nope/retry", json={})).status_code == 404
    r = await api.client.post(f"/api/runs/{run}/lanes/album-1/retry", json={"note": "fixed"})
    assert r.status_code == 202, r.text
    assert r.json() == {"run_id": run, "steps": ["p"]}
    events = api.state.db.events_since(run, 0)
    (retried,) = [e for e in events if e.type == "run.lane.retried"]
    assert retried.data["error"] == "X - One broke"
    assert retried.data["note"] == "fixed"
    await api.wait_finished(run)
    # Not failed any more: a second retry is refused.
    again = await api.client.post(f"/api/runs/{run}/lanes/album-1/retry", json={})
    assert again.status_code == 409


async def test_LANE_RETRY_1_refused_while_the_run_is_not_finished(api: Api) -> None:
    api.add_workflow("tagging", PER)
    run = finished_run(
        api, Lane("album-1", "X - One", "failed", None, steps=FAILED_AT_P), state="waiting_review"
    )
    r = await api.client.post(f"/api/runs/{run}/lanes/album-1/retry", json={})
    assert r.status_code == 409
    assert "waiting_review" in r.json()["error"]["message"]


async def test_LANE_RETRY_2a_check_says_when_the_current_workflow_can_be_used(api: Api) -> None:
    path = api.add_workflow("tagging", PER)
    run = finished_run(api, Lane("album-1", "X - One", "failed", None, steps=FAILED_AT_P))

    async def check() -> dict[str, object]:
        r = await api.client.get(f"/api/runs/{run}/retry-check", params={"album": "album-1"})
        assert r.status_code == 200, r.text
        return r.json()

    out = await check()
    assert out["retryable"] is True
    assert out["step"] == "p"
    assert out["error"] == "X - One broke"
    assert out["current"] == {
        "changed": False,
        "allowed": False,
        "reason": "the workflow file hasn't changed since the run started",
    }
    changed = PER + "  - {id: more, uses: test.echo, with: {message: more}}\n"
    path.write_text(changed, encoding="utf-8")
    assert (await check())["current"]["reason"] == "the current workflow isn't trusted"  # type: ignore[index]
    r = await api.client.post(f"/api/runs/{run}/lanes/album-1/retry", json={"workflow": "current"})
    assert r.status_code == 409
    api.state.db.trust(workflow_hash(changed), "tagging.yaml", "test", "main")
    assert (await check())["current"] == {"changed": True, "allowed": True, "reason": None}
    renamed = changed.replace("id: p,", "id: q,")
    path.write_text(renamed, encoding="utf-8")
    api.state.db.trust(workflow_hash(renamed), "tagging.yaml", "test", "main")
    assert (await check())["current"]["reason"] == "the current workflow has no step p"  # type: ignore[index]
    path.write_text(changed, encoding="utf-8")
    r = await api.client.post(f"/api/runs/{run}/lanes/album-1/retry", json={"workflow": "current"})
    assert r.status_code == 202, r.text
    job = api.state.db.job_for_run(run)
    assert job is not None
    assert job.payload["source"] == changed
    assert job.workflow_hash == workflow_hash(changed)


async def test_LANE_RETRY_8_retry_all_at_a_step_skips_what_it_cannot_retry(api: Api) -> None:
    api.add_workflow("tagging", PER)
    one = finished_run(api, Lane("album-1", "X - One", "failed", None, steps=FAILED_AT_P))
    two = finished_run(api, Lane("album-2", "X - Two", "failed", None, steps=FAILED_AT_P))
    finished_run(api, Lane("album-3", "X - Three", "failed", None, steps=FAILED_AT_A))
    r = await api.client.post(
        "/api/pipeline/retry",
        json={"profile": "main", "workflow": "tagging", "step_id": "p", "workflow_text": "current"},
    )
    assert r.status_code == 202, r.text
    assert r.json()["runs"] == []
    assert {s["album"] for s in r.json()["skipped"]} == {"album-1", "album-2"}
    r = await api.client.post(
        "/api/pipeline/retry", json={"profile": "main", "workflow": "tagging", "step_id": "p"}
    )
    out = r.json()
    assert sorted(out["runs"]) == sorted([one, two])
    assert sorted(out["albums"]) == ["album-1", "album-2"]
    assert out["skipped"] == []
    for run in (one, two):
        await api.wait_finished(run)


async def test_LANE_RETRY_5a_files_cleanup_failures_are_retried_by_album(
    api: Api, tmp_path: Path
) -> None:
    gone = tmp_path / "moved-away"
    source = wf(
        "{id: p, uses: test.per-album}",
        f"{{id: clean, uses: files.cleanup, with: {{path: '{gone}', missing: skip}}}}",
    )
    api.add_workflow("tagging", source)
    lane = Lane("album-1", "X - One", "failed", None, steps={"p": "succeeded", "clean": "failed"})
    run = finished_run(api, lane, input=str(gone), source=source)
    (row,) = [r for r in await pipeline(api) if r["run_id"] == run]
    assert (row["retryable"], row["reason"]) == (True, None)
    r = await api.client.post(f"/api/runs/{run}/lanes/album-1/retry", json={})
    assert r.status_code == 202, r.text
    assert r.json()["steps"] == ["clean"]
