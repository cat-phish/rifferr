from __future__ import annotations

import stat
from datetime import UTC, datetime
from pathlib import Path

import pytest

from rifferr.appdb import AppChangeSets, AppDB, AppLanes
from rifferr.core.changeset import ChangeSet, ChangeSource, FieldChange, TargetChange, TargetRef
from rifferr.engine import Event
from rifferr.engine.lanes import Hold, Lane
from rifferr.profile_store import app_db_path, data_root


def payload() -> dict[str, object]:
    return {"source": "name: t\nsteps: []\n"}


def test_WORKER_3_app_db_is_a_private_sqlite_file(tmp_path: Path) -> None:
    db = AppDB(tmp_path / "d" / "rifferr.db")
    assert stat.S_IMODE((tmp_path / "d" / "rifferr.db").stat().st_mode) == 0o600
    assert db.path.read_bytes().startswith(b"SQLite format 3")


def test_WORKER_3_data_root_precedence(tmp_path: Path) -> None:
    assert data_root({"RIFFERR_DATA_DIR": "/d", "RIFFERR_CONFIG_DIR": "/c"}) == Path("/d")
    assert data_root({"RIFFERR_CONFIG_DIR": "/config"}) == Path("/config")
    assert data_root({"XDG_DATA_HOME": "/x"}) == Path("/x/rifferr")
    assert data_root({"HOME": "/h"}) == Path("/h/.local/share/rifferr")
    assert app_db_path({"RIFFERR_DATA_DIR": "/d"}) == Path("/d/rifferr.db")


def test_WORKER_3_claim_is_oldest_first_and_per_profile(tmp_path: Path) -> None:
    db = AppDB(tmp_path / "a.db")
    a = db.submit("main", payload())  # type: ignore[arg-type]
    db.submit("other", payload())  # type: ignore[arg-type]
    b = db.submit("main", payload())  # type: ignore[arg-type]
    claimed = db.claim_next("main")
    assert claimed is not None
    assert (claimed.run_id, claimed.state) == (a.run_id, "running")
    second = db.claim_next("main")
    assert second is not None
    assert second.run_id == b.run_id
    assert db.claim_next("main") is None


def test_WORKER_3_claim_is_exclusive_across_connections(tmp_path: Path) -> None:
    one, two = AppDB(tmp_path / "a.db"), AppDB(tmp_path / "a.db")
    one.submit("main", payload())  # type: ignore[arg-type]
    claims = [one.claim_next("main"), two.claim_next("main")]
    assert sum(c is not None for c in claims) == 1


def test_WORKER_3_finish_and_cancel_only_from_the_right_state(tmp_path: Path) -> None:
    db = AppDB(tmp_path / "a.db")
    job = db.submit("main", payload())  # type: ignore[arg-type]
    assert not db.finish(job.run, "succeeded")  # not running yet
    assert db.cancel_queued(job.run)
    assert not db.cancel_queued(job.run)
    assert db.claim_next("main") is None


def test_WORKER_4_event_store_enforces_sequence(tmp_path: Path) -> None:
    db = AppDB(tmp_path / "a.db")
    now = datetime(2026, 11, 11, tzinfo=UTC)
    e1 = Event(seq=1, ts=now, run_id="r", type="run.started", data={"x": [1, "a"]})
    db.append_event(e1)
    with pytest.raises(ValueError, match="expected seq 2"):
        db.append_event(Event(seq=3, ts=now, run_id="r", type="run.finished"))
    assert db.events_since("r", 0) == [e1]
    assert db.last_seq("r") == 1


def test_WORKER_4_a_batch_drops_only_its_out_of_order_event(tmp_path: Path) -> None:
    db = AppDB(tmp_path / "a.db")
    now = datetime(2026, 11, 11, tzinfo=UTC)
    events = [Event(seq=n, ts=now, run_id="r", type="run.step.log") for n in (1, 2, 4, 3)]
    assert db.append_events(events) == [None, None, "run r: expected seq 3, got 4", None]
    assert [e.seq for e in db.events_since("r", 0)] == [1, 2, 3]


def test_CHANGESET_13_only_run_jobs_have_unique_run_ids(tmp_path: Path) -> None:
    import sqlite3

    db = AppDB(tmp_path / "a.db")
    job = db.submit("main", payload())  # type: ignore[arg-type]
    conn = db._conn  # pyright: ignore[reportPrivateUsage]
    insert = (
        "INSERT INTO jobs (id, profile, kind, run_id, state, payload, created_at)"
        " VALUES (?, 'main', ?, ?, 'queued', '{}', 'now')"
    )
    conn.execute(insert, ("d1", "review_decision", job.run_id))
    conn.execute(insert, ("d2", "review_decision", job.run_id))
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(insert, ("r2", "run", job.run_id))


def test_IN_PLACE_4_busy_albums_are_unfinished_lanes_of_other_runs(tmp_path: Path) -> None:
    from rifferr.appdb import AppLanes
    from rifferr.engine.lanes import Lane

    db = AppDB(tmp_path / "a.db")
    lanes = AppLanes(db)
    me = db.submit("main", payload()).run  # type: ignore[arg-type]
    other = db.submit("main", payload()).run  # type: ignore[arg-type]
    done = db.submit("main", payload()).run  # type: ignore[arg-type]
    elsewhere = db.submit("other", payload()).run  # type: ignore[arg-type]
    lanes.save(me, [Lane("1", "mine", "active", "s")])
    lanes.save(other, [Lane("2", "B", "waiting", "s"), Lane("3", "C", "done", None)])
    lanes.save(done, [Lane("4", "D", "active", "s")])
    lanes.save(elsewhere, [Lane("5", "E", "active", "s")])
    db._conn.execute("UPDATE jobs SET state = 'failed' WHERE run_id = ?", (done,))  # pyright: ignore[reportPrivateUsage]
    assert lanes.busy(me) == {"2": other}


def test_IN_PLACE_6a_seen_albums_are_earlier_runs_of_the_same_workflow(tmp_path: Path) -> None:
    from rifferr.appdb import AppLanes
    from rifferr.engine.lanes import Lane

    db = AppDB(tmp_path / "a.db")
    lanes = AppLanes(db)
    me = db.submit("main", payload(), workflow="tidy").run  # type: ignore[arg-type]
    before = db.submit("main", payload(), workflow="tidy").run  # type: ignore[arg-type]
    other = db.submit("main", payload(), workflow="import").run  # type: ignore[arg-type]
    lanes.save(me, [Lane("0", "mine", "active", "s")])
    lanes.save(
        before,
        [
            Lane("1", "A", "done", None),
            Lane("2", "B", "failed", None),
            Lane("3", "C", "cancelled", None),
        ],
    )
    lanes.save(other, [Lane("4", "D", "done", None)])
    assert lanes.seen(me) == {"1", "2"}


def test_UNDO_STEP_10_undo_and_reopen_jobs_are_claimed_first(tmp_path: Path) -> None:
    db = AppDB(tmp_path / "rifferr.db")
    run = db.submit("main", payload())  # type: ignore[arg-type]
    decision = db.submit_job("main", "review_decision", {}, run.run_id)
    undo = db.submit_job("main", "undo", {}, run.run_id)
    reopen = db.submit_job("main", "reopen", {}, run.run_id)
    order = [db.claim_next("main") for _ in range(4)]
    assert [j.id for j in order if j] == [undo.id, reopen.id, decision.id, run.id]


def test_WORKER_16_decisions_drain_before_a_resumed_run(tmp_path: Path) -> None:
    db = AppDB(tmp_path / "rifferr.db")
    run = db.submit("main", payload())  # type: ignore[arg-type]
    # The run is older than every decision, as a run resumed by the first decision is.
    decisions = [db.submit_job("main", "choice_apply", {}, run.run_id) for _ in range(10)]
    undo = db.submit_job("main", "undo", {}, run.run_id)
    order = [j.id for j in (db.claim_next("main") for _ in range(12)) if j]
    assert order == [undo.id, *(d.id for d in decisions), run.id]


def test_events_since_filters_by_types_and_uses_index(tmp_path: Path) -> None:
    db = AppDB(tmp_path / "a.db")
    now = datetime(2026, 11, 11, tzinfo=UTC)
    db.append_events(
        [
            Event(seq=1, ts=now, run_id="r", type="run.started"),
            Event(seq=2, ts=now, run_id="r", type="run.step.started", step_id="s1"),
            Event(seq=3, ts=now, run_id="r", type="run.step.log", step_id="s1"),
            Event(seq=4, ts=now, run_id="r", type="run.step.log", step_id="s1"),
            Event(seq=5, ts=now, run_id="r", type="run.step.finished", step_id="s1"),
        ]
    )
    assert db.events_since("r", 0, types=()) == []
    filtered = db.events_since("r", 0, types=("run.step.started", "run.step.finished"))
    assert [(e.seq, e.type) for e in filtered] == [
        (2, "run.step.started"),
        (5, "run.step.finished"),
    ]
    after = db.events_since("r", 2, types=("run.step.started", "run.step.finished"))
    assert [(e.seq, e.type) for e in after] == [(5, "run.step.finished")]
    plan = " ".join(
        str(r[3])
        for r in db._conn.execute(  # pyright: ignore[reportPrivateUsage]
            "EXPLAIN QUERY PLAN SELECT * FROM events"
            " WHERE run_id = ? AND type IN (?, ?) AND seq > ?",
            ("r", "run.step.started", "run.step.finished", 0),
        ).fetchall()
    )
    assert "events_run_type_seq" in plan


def test_events_since_limit(tmp_path: Path) -> None:
    db = AppDB(tmp_path / "a.db")
    now = datetime(2026, 11, 11, tzinfo=UTC)
    db.append_events(
        [
            Event(seq=i, ts=now, run_id="r", type="run.step.log" if i % 2 else "run.step.started")
            for i in range(1, 9)
        ]
    )
    assert [e.seq for e in db.events_since("r", 0, limit=3)] == [1, 2, 3]
    assert [e.seq for e in db.events_since("r", 3, limit=3)] == [4, 5, 6]
    assert [e.seq for e in db.events_since("r", 6, limit=3)] == [7, 8]
    assert [e.seq for e in db.events_since("r", 8, limit=3)] == []
    assert [e.seq for e in db.events_since("r", 0, types=("run.step.started",), limit=2)] == [2, 4]


def test_changesets_for_run_page_and_batch_decisions(tmp_path: Path) -> None:
    db = AppDB(tmp_path / "a.db")
    store = AppChangeSets(db)
    now = datetime(2026, 11, 11, tzinfo=UTC)
    for i in range(5):
        cs = ChangeSet(
            id=f"cs-{i}",
            profile="main",
            run_id="r1",
            step_id="s1" if i < 4 else "s2",
            source=ChangeSource(kind="step", name="tags.script"),
            targets=[
                TargetChange(
                    target=TargetRef(scope="album", id=str(i)),
                    changes=[FieldChange(field="genre", op="set", old="Pop", new="Rock")],
                )
            ],
            created_at=now,
        )
        store.add(cs)
        if i % 2 == 0:
            store.set_state(cs.id, "applied", resolved_by="ui", decisions={0: True, 1: False})

    total, page = store.for_run_page("r1", step_id="s1", offset=1, limit=2)
    assert total == 4
    assert [s.changeset.id for s in page] == ["cs-1", "cs-2"]
    assert page[0].decisions == {}
    assert page[1].decisions == {0: True, 1: False}

    total_applied, applied = store.for_run_page("r1", state="applied", offset=0, limit=10)
    assert total_applied == 3
    assert [s.changeset.id for s in applied] == ["cs-0", "cs-2", "cs-4"]

    total_oob, empty = store.for_run_page("r1", offset=99, limit=10)
    assert total_oob == 5
    assert empty == []


def _suspended_at(db: AppDB, steps: list[str], *lanes: tuple[str, str, list[Hold]]) -> str:
    """A run job of ``steps`` suspended with lanes (key, position, holds)."""
    job = db.submit("main", payload())  # type: ignore[arg-type]
    while (claimed := db.claim_next("main")) is not None and claimed.id != job.id:
        pass
    db.set_step_order(job.run, steps)
    AppLanes(db).save(job.run, [Lane(k, k, "waiting", pos, holds) for k, pos, holds in lanes])
    assert db.suspend(job.run, steps[0], [], [])
    return job.run


def test_BATCH_STEPS_17_resume_index_is_the_earliest_resumed_lane(tmp_path: Path) -> None:
    db = AppDB(tmp_path / "rifferr.db")
    steps = ["a", "b", "c", "d"]
    run = _suspended_at(
        db,
        steps,
        ("x", "b", [Hold("cover", "held")]),  # still held: not resumed
        ("y", "c", [Hold("cover", "done")]),
        ("z", "d", [Hold("cover", "done")]),
    )
    AppLanes(db).resolve_hold(run, "done")
    assert db.requeue_if_released(run)
    job = db.job_for_run(run)
    assert job is not None
    assert job.next_step_index == 2


def test_BATCH_STEPS_17_lowest_index_first_then_oldest(tmp_path: Path) -> None:
    db = AppDB(tmp_path / "rifferr.db")
    steps = ["a", "b", "c"]
    late = _suspended_at(db, steps, ("x", "c", []))
    early = _suspended_at(db, steps, ("y", "b", []))
    assert db.requeue(late)
    assert db.requeue(early)
    fresh = db.submit("main", payload())  # type: ignore[arg-type]
    batch = db.submit_job("main", "batch", {}, None, next_step_index=1)
    decision = db.submit_job("main", "choice_apply", {}, late)
    order = [j.run_id or j.id for j in (db.claim_next("main") for _ in range(5)) if j]
    assert order == [decision.run_id, fresh.run_id, early, batch.id, late]
    job = db.job(fresh.id)
    assert job is not None
    assert job.next_step_index == 0
