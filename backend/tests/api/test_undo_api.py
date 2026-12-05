"""F-UNDO-STEP: the reopen and decisions routes (UNDO-STEP-1, -2, -4 .. -8)."""

from __future__ import annotations

from typing import Any

import pytest

from rifferr.api.routes import undo
from rifferr.appdb import AppDecisions, AppLanes
from rifferr.engine import Lane
from rifferr.trust import workflow_hash
from tests.api.conftest import Api
from tests.worker.conftest import wf

SOURCE = wf(
    "{id: a, uses: test.echo, with: {message: hi}}",
    "{id: p, uses: test.per-album}",
    "{id: q, uses: test.per-album}",
)
DONE = {"a": "succeeded", "p": "succeeded", "q": "succeeded"}


def run_with(api: Api, lane: Lane, state: str = "succeeded") -> str:
    db = api.state.db
    run = db.submit(
        "main", {"source": SOURCE, "vars": {}}, workflow="w", workflow_hash=workflow_hash(SOURCE)
    ).run
    AppLanes(db).save(run, [lane])
    db._conn.execute(  # pyright: ignore[reportPrivateUsage]
        "UPDATE jobs SET state = ? WHERE run_id = ?", (state, run)
    )
    return run


async def test_UNDO_STEP_5_targets_are_per_album_steps_first_is_start_over(
    api: Api,
) -> None:
    run = run_with(api, Lane("album-1", "X - One", "done", None, steps=DONE))
    r = await api.client.get(f"/api/runs/{run}/lanes/album-1/reopen")
    assert r.status_code == 200
    assert r.json() == {
        "steps": [
            {"id": "p", "start_over": True, "not_undone": [], "current_problem": None},
            {"id": "q", "start_over": False, "not_undone": [], "current_problem": None},
        ],
        "problem": None,
        "workflow_changed": False,
    }


async def test_UNDO_STEP_1_reopen_queues_a_job_with_the_later_steps(api: Api) -> None:
    run = run_with(api, Lane("album-1", "X - One", "done", None, steps=DONE))
    r = await api.client.post(f"/api/runs/{run}/lanes/album-1/reopen", json={"to_step": "p"})
    assert r.status_code == 202
    job = api.state.db.job(r.json()["job_id"])
    assert job is not None
    assert (job.kind, job.payload["steps"], job.payload["album"]) == (
        "reopen",
        ["p", "q"],
        "album-1",
    )


async def test_UNDO_STEP_2_refused_while_running_and_for_bad_steps(api: Api) -> None:
    run = run_with(api, Lane("album-1", "X - One", "done", None, steps=DONE))
    r = await api.client.post(f"/api/runs/{run}/lanes/album-1/reopen", json={"to_step": "a"})
    assert r.status_code == 400  # runs once for the whole run (the import)
    busy = run_with(api, Lane("album-1", "X - One", "done", None, steps=DONE), "running")
    r = await api.client.post(f"/api/runs/{busy}/lanes/album-1/reopen", json={"to_step": "p"})
    assert r.status_code == 409
    r = await api.client.get(f"/api/runs/{busy}/lanes/album-1/reopen")
    assert "running" in r.json()["problem"]
    failed = run_with(api, Lane("album-1", "X - One", "failed", None, steps=DONE), "failed")
    r = await api.client.post(f"/api/runs/{failed}/lanes/album-1/reopen", json={"to_step": "p"})
    assert r.status_code == 409
    assert "retry it instead" in r.json()["error"]["message"]


async def test_UNDO_STEP_6_and_7_decisions_list_groups_and_undoes(api: Api) -> None:
    run = run_with(api, Lane("album-1", "X - One", "done", None, steps=DONE))
    AppLanes(api.state.db).save(run, [Lane("album-2", "X - Two", "done", None, steps=DONE)])
    log = AppDecisions(api.state.db)
    ids = [
        log.add(
            profile="main",
            kind="choice",
            run_id=run,
            album_ids=[a],
            step_id="q",
            label="One artist",
            by="ui",
        )
        for a in ("album-1", "album-2")
    ]
    log.add(
        profile="main",
        kind="import",
        run_id=run,
        album_ids=[],
        step_id="a",
        label="Import: apply",
        by="ui",
    )
    r = await api.client.get("/api/decisions", params={"profile": "main"})
    assert r.status_code == 200
    rows = r.json()
    assert [(d["kind"], d["undoable"]) for d in rows] == [("import", False), ("choice", True)]
    assert "Undo this run" in rows[0]["why"]  # UNDO-STEP-8
    assert sorted(rows[1]["ids"]) == sorted(ids)
    assert sorted(rows[1]["albums"]) == ["X - One", "X - Two"]
    r = await api.client.post("/api/decisions/undo", json={"ids": rows[1]["ids"]})
    assert r.status_code == 202
    assert len(r.json()["jobs"]) == 2
    assert r.json()["failed"] == []
    r = await api.client.post("/api/decisions/undo", json={"ids": [rows[0]["id"]]})
    assert r.status_code == 409


async def test_UNDO_STEP_8_import_decisions_are_logged_but_not_undoable(api: Api) -> None:
    run = run_with(api, Lane("album-1", "X - One", "done", None, steps=DONE))
    entry = AppDecisions(api.state.db).add(
        profile="main",
        kind="import",
        run_id=run,
        album_ids=["album-1"],
        step_id="a",
        label="Import: apply",
        by="ui",
    )
    r = await api.client.post("/api/decisions/undo", json={"ids": [entry]})
    assert r.status_code == 409
    assert "Undo this run" in r.json()["error"]["message"]


async def test_UNDO_STEP_11_bulk_reopen_queues_each_album_and_lists_the_rest(api: Api) -> None:
    run = run_with(api, Lane("album-1", "X - One", "done", None, steps=DONE))
    AppLanes(api.state.db).save(
        run,
        [
            Lane("album-2", "X - Two", "waiting", None, steps={"a": "succeeded", "p": "waiting"}),
            Lane("album-3", "X - Three", "failed", None, steps=DONE),
        ],
    )
    albums = [{"run_id": run, "album_id": a} for a in ("album-1", "album-2", "album-3", "nope")]
    r = await api.client.post("/api/reopen/check", json={"albums": albums})
    assert r.status_code == 200
    assert r.json()["steps"] == ["p"]  # album-2 never reached q
    assert [b["album_id"] for b in r.json()["blocked"]] == ["album-3", "nope"]
    r = await api.client.post("/api/reopen", json={"albums": albums, "start_over": True})
    assert r.status_code == 202
    assert len(r.json()["jobs"]) == 2
    assert {s["album_id"]: s["reason"] for s in r.json()["skipped"]} == {
        "album-3": "the album is failed (retry it instead)",
        "nope": "not found",
    }
    jobs = [api.state.db.job(j) for j in r.json()["jobs"]]
    assert {(j.payload["album"], j.payload["to_step"]) for j in jobs if j} == {
        ("album-1", "p"),
        ("album-2", "p"),
    }


async def test_UNDO_STEP_3_bulk_reopen_passes_force_and_keeps_album_order(api: Api) -> None:
    run = run_with(api, Lane("album-1", "X - One", "done", None, steps=DONE))
    AppLanes(api.state.db).save(run, [Lane("album-2", "X - Two", "done", None, steps=DONE)])
    albums = [{"run_id": run, "album_id": a} for a in ("album-2", "album-1")]
    r = await api.client.post(
        "/api/reopen", json={"albums": albums, "start_over": True, "force": ["/m/a.flac"]}
    )
    assert r.status_code == 202
    jobs = [api.state.db.job(j) for j in r.json()["jobs"]]
    assert [(j.payload["album"], j.payload["force"]) for j in jobs if j] == [
        ("album-2", ["/m/a.flac"]),
        ("album-1", ["/m/a.flac"]),
    ]


async def test_UNDO_STEP_11_to_step_skips_albums_that_never_reached_it(api: Api) -> None:
    run = run_with(api, Lane("album-1", "X - One", "done", None, steps=DONE))
    AppLanes(api.state.db).save(
        run, [Lane("album-2", "X - Two", "waiting", None, steps={"a": "succeeded", "p": "waiting"})]
    )
    albums = [{"run_id": run, "album_id": a} for a in ("album-1", "album-2")]
    r = await api.client.post("/api/reopen", json={"albums": albums, "to_step": "q"})
    assert len(r.json()["jobs"]) == 1
    assert r.json()["skipped"][0]["album_id"] == "album-2"
    r = await api.client.post("/api/reopen", json={"albums": albums})
    assert r.status_code == 400


SHELL = wf(
    "{id: a, uses: test.echo, with: {message: hi}}",
    "{id: p, uses: test.per-album}",
    "{id: cmd, uses: shell, with: {run: [echo, hi]}}",
    "{id: emit, uses: shell, with: {run: [echo, '{}'], emits: changes}}",
    "{id: q, uses: test.per-album}",
)
SHELL_DONE = {"a": "succeeded", "p": "succeeded", "cmd": "succeeded", "q": "succeeded"}


async def test_UNDO_STEP_16_targets_name_the_steps_undo_cant_revert(api: Api) -> None:
    db = api.state.db
    run = db.submit(
        "main", {"source": SHELL, "vars": {}}, workflow="w", workflow_hash=workflow_hash(SHELL)
    ).run
    AppLanes(db).save(run, [Lane("album-1", "X - One", "done", None, steps=SHELL_DONE)])
    db._conn.execute(  # pyright: ignore[reportPrivateUsage]
        "UPDATE jobs SET state = 'succeeded' WHERE run_id = ?", (run,)
    )
    r = await api.client.get(f"/api/runs/{run}/lanes/album-1/reopen")
    by_step = {s["id"]: s["not_undone"] for s in r.json()["steps"]}
    assert by_step == {"p": ["cmd"], "cmd": ["cmd"], "q": []}  # emits: changes is journaled
    albums = [{"run_id": run, "album_id": "album-1"}]
    r = await api.client.post("/api/reopen/check", json={"albums": albums})
    assert r.json()["not_undone"] == {
        "p": ["cmd"],
        "cmd": ["cmd"],
        "q": [],
        "start_over": ["cmd"],
    }


async def test_UNDO_STEP_12_a_bulk_check_parses_each_workflow_once(
    api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A check of many albums of one workflow must not parse it per album and step: with
    114 albums that blocked the server for minutes (2026-12-04)."""
    parsed: list[str] = []
    real = undo._parse_steps  # pyright: ignore[reportPrivateUsage]

    def counting(state: Any, job: Any) -> Any:
        parsed.append(job.run)
        return real(state, job)

    monkeypatch.setattr(undo, "_parse_steps", counting)
    undo._STEPS_CACHE.clear()  # pyright: ignore[reportPrivateUsage]
    runs = [run_with(api, Lane("album-1", "X - One", "done", None, steps=DONE)) for _ in range(5)]
    albums = [{"run_id": run, "album_id": "album-1"} for run in runs]
    r = await api.client.post("/api/reopen/check", json={"albums": albums})
    assert r.status_code == 200, r.text
    assert r.json()["steps"]
    assert len(parsed) == 1  # five runs of the same workflow text


def tagging_run(api: Api, *lanes: Lane, state: str = "succeeded") -> str:
    db = api.state.db
    run = db.submit(
        "main",
        {"source": SOURCE, "vars": {}},
        workflow="tagging",
        workflow_hash=workflow_hash(SOURCE),
    ).run
    AppLanes(db).save(run, list(lanes))
    db._conn.execute(  # pyright: ignore[reportPrivateUsage]
        "UPDATE jobs SET state = ? WHERE run_id = ?", (state, run)
    )
    return run


async def test_UNDO_STEP_17_reopen_with_the_current_workflow(api: Api) -> None:
    path = api.add_workflow("tagging", SOURCE)
    run = tagging_run(api, Lane("album-1", "X - One", "done", None, steps=DONE))
    url = f"/api/runs/{run}/lanes/album-1/reopen"
    # unchanged: the stored text is the current one, so the reopen runs it as stored
    r = await api.client.post(url, json={"to_step": "q", "workflow": "current"})
    assert r.status_code == 202, r.text
    job = api.state.db.job(r.json()["job_id"])
    assert job is not None
    assert "current" not in job.payload

    changed = SOURCE.replace("id: q, uses: test.per-album", "id: q2, uses: test.per-album")
    path.write_text(changed, encoding="utf-8")
    targets = (await api.client.get(url)).json()
    assert targets["workflow_changed"] is True
    assert [s["current_problem"] for s in targets["steps"]] == [
        "the current workflow isn't trusted",
        "the current workflow isn't trusted",
    ]
    r = await api.client.post(url, json={"to_step": "p", "workflow": "current"})
    assert r.status_code == 409
    assert "isn't trusted" in r.json()["error"]["message"]

    api.state.db.trust(workflow_hash(changed), "tagging.yaml", "test", "main")
    targets = (await api.client.get(url)).json()
    assert [s["current_problem"] for s in targets["steps"]] == [
        None,
        "the current workflow has no step q",
    ]
    r = await api.client.post(url, json={"to_step": "p", "workflow": "current"})
    assert r.status_code == 202, r.text
    job = api.state.db.job(r.json()["job_id"])
    assert job is not None
    assert job.payload["current"] == {"source": changed, "called": {}}


async def test_UNDO_STEP_17_other_open_lanes_must_keep_their_step(api: Api) -> None:
    path = api.add_workflow("tagging", SOURCE)
    run = tagging_run(
        api,
        Lane("album-1", "X - One", "waiting", "q", steps={"a": "succeeded", "p": "succeeded"}),
        Lane("album-2", "Y - Two", "waiting", "p", steps={"a": "succeeded", "p": "waiting"}),
        state="waiting_review",
    )
    changed = SOURCE.replace("id: q, uses: test.per-album", "id: q2, uses: test.per-album")
    path.write_text(changed, encoding="utf-8")
    api.state.db.trust(workflow_hash(changed), "tagging.yaml", "test", "main")
    # album-1 sits at q, which the current workflow dropped: album-2 can't switch the run
    r = await api.client.post(
        f"/api/runs/{run}/lanes/album-2/reopen", json={"to_step": "p", "workflow": "current"}
    )
    assert r.status_code == 409, r.text
    assert "no step q" in r.json()["error"]["message"]


async def test_UNDO_STEP_17_bulk_skips_runs_that_cant_switch(api: Api) -> None:
    path = api.add_workflow("tagging", SOURCE)
    ok = tagging_run(api, Lane("album-1", "X - One", "done", None, steps=DONE))
    other = run_with(api, Lane("album-1", "Z - Three", "done", None, steps=DONE))
    changed = SOURCE + "  - {id: more, uses: test.echo, with: {message: more}}\n"
    path.write_text(changed, encoding="utf-8")
    api.state.db.trust(workflow_hash(changed), "tagging.yaml", "test", "main")
    albums = [{"run_id": ok, "album_id": "album-1"}, {"run_id": other, "album_id": "album-1"}]
    check = await api.client.post("/api/reopen/check", json={"albums": albums})
    assert check.json()["workflow_changed"] is True
    r = await api.client.post(
        "/api/reopen", json={"albums": albums, "start_over": True, "workflow": "current"}
    )
    assert r.status_code == 202, r.text
    out = r.json()
    assert len(out["jobs"]) == 1
    (skipped,) = out["skipped"]
    assert skipped["run_id"] == other
    assert "workflow file is gone" in skipped["reason"]
