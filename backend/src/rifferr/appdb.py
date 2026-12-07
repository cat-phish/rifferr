"""The app DB (F-WORKER): a SQLite file shared by the server and its workers.

M0 holds only the job table and the event store. F-API extends it (and owns
schema migrations). Access goes through the standard library ``sqlite3`` module.
"""

from __future__ import annotations

import importlib.resources
import json
import os
import re
import sqlite3
from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, JsonValue

from rifferr.api.security import SessionRecord
from rifferr.core.changeset import ApplyResult, ChangeSet, ChangeSetState, JournalEntry
from rifferr.core.choices import ChoiceAI, ChoiceReview, with_ai
from rifferr.core.covers import CoverReview
from rifferr.core.files import CleanupDecision
from rifferr.core.ids import new_ulid
from rifferr.core.imports import ImportDecision, ImportDecisionState
from rifferr.core.moves import MoveConflict
from rifferr.core.notify import Notification, QueueRef
from rifferr.core.prune import PruneDecision
from rifferr.core.review import GateState, HeldEdit, ReviewGate
from rifferr.core.snapshot import AlbumSnapshot
from rifferr.core.triggers import DedupRecord
from rifferr.dblocks import log_lock
from rifferr.engine.changesets import StoredChangeSet
from rifferr.engine.events import Event
from rifferr.engine.journal import (
    JournalError,
    completed,
    failed,
    progressed,
    recovered,
    undone,
)
from rifferr.engine.lanes import FINAL_LANE_STATES, Hold, Lane

JobState = Literal["queued", "running", "waiting_review", "succeeded", "failed", "cancelled"]
#: ``run``: the run record itself (API-6). ``review_decision``: apply or reject a
#: ChangeSet (CHANGESET-13). ``undo``: undo a journal entry or a run (C-JOURNAL).
#: ``review_reject``: undo a run rejected at a review gate, then end it (REVIEW-8).
#: ``manual_apply``: apply manual ChangeSets from the tag grid (TAG-GRID-8).
#: ``repropose``: propose a conflicted ChangeSet again on current values (REVIEW-QUEUE-5).
JobKind = Literal[
    "run",
    "review_decision",
    "undo",
    "review_reject",
    "manual_apply",
    "repropose",
    "import_decision",
    "import_lookup",
    "import_edition",
    "cleanup_apply",
    "import_undo",
    "cover_apply",
    "choice_apply",
    "move_retry",
    "prune_apply",
    "gate_apply",
    "library_remove",
    "library_promote",
    "reopen",
]

#: ChangeSet states that still hold a suspended run (CHANGESET-7).
HOLDING_CHANGESETS = ("proposed", "conflicted")

_MIGRATION_FILE = re.compile(r"^(\d{3})_([a-z0-9_]+)\.sql$")


def migrations() -> list[tuple[int, str, str]]:
    """``(version, name, sql)`` for every migration shipped in ``rifferr.migrations``."""
    found: list[tuple[int, str, str]] = []
    for entry in importlib.resources.files("rifferr.migrations").iterdir():
        m = _MIGRATION_FILE.match(entry.name)
        if m:
            found.append((int(m[1]), m[2], entry.read_text(encoding="utf-8")))
    found.sort()
    versions = [v for v, _, _ in found]
    if versions != list(range(1, len(found) + 1)):
        raise RuntimeError(
            f"app DB migrations must be numbered 001, 002, ... without gaps: {versions}"
        )
    return found


def schema_version(conn: sqlite3.Connection) -> int:
    row = conn.execute("SELECT COALESCE(MAX(version), 0) FROM schema_version").fetchone()
    return int(row[0])


def migrate(conn: sqlite3.Connection) -> int:
    """Apply pending migrations in order (API-1). Safe when several processes start at once:
    each migration records its version first, so a second process applying the same one
    fails on the primary key and rolls back. Returns the resulting version."""
    conn.execute(
        "CREATE TABLE IF NOT EXISTS schema_version ("
        " version INTEGER PRIMARY KEY, name TEXT NOT NULL, applied_at TEXT NOT NULL)"
    )
    for version, name, sql in migrations():
        if version <= schema_version(conn):
            continue
        script = (
            "BEGIN IMMEDIATE;\n"
            "INSERT INTO schema_version (version, name, applied_at)"
            f" VALUES ({version}, '{name}', '{_now()}');\n"
            f"{sql}\nCOMMIT;"
        )
        try:
            conn.executescript(script)
        except sqlite3.IntegrityError:
            conn.rollback()  # applied by another process meanwhile
    return schema_version(conn)


class Job(BaseModel):
    id: str
    profile: str
    kind: JobKind
    run_id: str | None
    state: JobState
    payload: dict[str, JsonValue]
    error: str | None = None
    created_at: datetime
    claimed_at: datetime | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None
    workflow: str | None = None
    workflow_hash: str | None = None
    trigger: str | None = None
    """What started a run job: manual, watch, schedule or webhook (F-TRIGGERS)."""
    input: str | None = None
    """The run's ``{{ run.input }}`` as given by its trigger (F-TRIGGERS)."""
    result: JsonValue = None
    """What a finished non-run job did (e.g. an undo's report)."""

    @property
    def run(self) -> str:
        """The run id of a ``run`` job (always set for that kind)."""
        if self.run_id is None:
            raise ValueError(f"job {self.id} ({self.kind}) has no run")
        return self.run_id


def _now() -> str:
    return datetime.now(UTC).isoformat()


class _LockLoggingConnection(sqlite3.Connection):
    """Logs who holds the app DB when a statement times out on its lock (B-079)."""

    db_path: Path | None = None

    def execute(self, sql: str, parameters: Any = (), /) -> sqlite3.Cursor:
        try:
            return super().execute(sql, parameters)
        except sqlite3.OperationalError as exc:
            if self.db_path is not None:
                log_lock(self.db_path, exc)
            raise


class AppDB:
    """One connection per process; open it in the thread that uses it."""

    def __init__(self, path: Path) -> None:
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        # Create with 0o600 before sqlite3 opens it: no world-readable window.
        if not path.exists():
            fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
            os.close(fd)
        self._conn = sqlite3.connect(
            path, isolation_level=None, timeout=30.0, factory=_LockLoggingConnection
        )
        self._conn.db_path = path
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA busy_timeout=30000")
        migrate(self._conn)
        path.chmod(0o600)
        for suffix in ("-wal", "-shm"):
            side = Path(f"{path}{suffix}")
            if side.exists():
                side.chmod(0o600)

    def close(self) -> None:
        self._conn.close()

    # -- jobs ------------------------------------------------------------------

    def submit(
        self,
        profile: str,
        payload: dict[str, JsonValue],
        run_id: str | None = None,
        *,
        workflow: str | None = None,
        workflow_hash: str | None = None,
        trigger: str = "manual",
        input: str | None = None,
    ) -> Job:
        job_id, run_id = new_ulid(), run_id or new_ulid()
        self._conn.execute(
            "INSERT INTO jobs (id, profile, kind, run_id, state, payload, created_at,"
            " workflow, workflow_hash, trigger, input)"
            " VALUES (?, ?, 'run', ?, 'queued', ?, ?, ?, ?, ?, ?)",
            (
                job_id,
                profile,
                run_id,
                json.dumps(payload),
                _now(),
                workflow,
                workflow_hash,
                trigger,
                input,
            ),
        )
        job = self.job_for_run(run_id)
        assert job is not None
        return job

    def submit_job(
        self, profile: str, kind: JobKind, payload: dict[str, JsonValue], run_id: str | None
    ) -> Job:
        """Queue a job that isn't a run (e.g. a review decision about one of its ChangeSets)."""
        if kind == "run":
            raise ValueError("use submit() for runs")
        job_id = new_ulid()
        row = self._conn.execute(
            "INSERT INTO jobs (id, profile, kind, run_id, state, payload, created_at)"
            " VALUES (?, ?, ?, ?, 'queued', ?, ?) RETURNING *",
            (job_id, profile, kind, run_id, json.dumps(payload), _now()),
        ).fetchone()
        return _job(row)

    def job(self, job_id: str) -> Job | None:
        row = self._conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        return _job(row) if row else None

    def claim_next(self, profile: str) -> Job | None:
        """Atomically move the oldest queued job of ``profile`` to ``running``: undo and
        reopen jobs first (UNDO-STEP-10), then other non-run jobs, then runs (WORKER-16)."""
        row = self._conn.execute(
            "UPDATE jobs SET state = 'running', claimed_at = ? WHERE id = ("
            "  SELECT id FROM jobs WHERE profile = ? AND state = 'queued'"
            # UNDO-STEP-10: undo and reopen jobs go before everything else queued.
            # WORKER-16: runs last, so one resume follows all queued decisions.
            "  ORDER BY kind IN ('undo', 'reopen') DESC, kind != 'run' DESC, created_at, id"
            "  LIMIT 1"
            ") AND state = 'queued' RETURNING *",
            (_now(), profile),
        ).fetchone()
        return _job(row) if row else None

    def finish(self, run_id: str, state: JobState, error: str | None = None) -> bool:
        """Mark a running job finished. False if it wasn't running (e.g. already failed)."""
        cur = self._conn.execute(
            "UPDATE jobs SET state = ?, error = ?, finished_at = ?"
            " WHERE run_id = ? AND kind = 'run' AND state = 'running'",
            (state, error, _now(), run_id),
        )
        return cur.rowcount == 1

    def finish_job(
        self,
        job_id: str,
        state: JobState,
        error: str | None = None,
        result: JsonValue = None,
    ) -> bool:
        """Like ``finish``, by job id (for jobs that aren't runs), with an optional result."""
        cur = self._conn.execute(
            "UPDATE jobs SET state = ?, error = ?, finished_at = ?, result = ?"
            " WHERE id = ? AND state = 'running'",
            (state, error, _now(), None if result is None else json.dumps(result), job_id),
        )
        return cur.rowcount == 1

    def suspend(
        self, run_id: str, after: str, holds: list[str], gates: list[str] | None = None
    ) -> bool:
        """running -> waiting_review until ``holds`` (ChangeSet ids) and ``gates`` (review
        gate ids) are resolved; the run then resumes after step ``after`` (RUN-14)."""
        cur = self._conn.execute(
            "UPDATE jobs SET state = 'waiting_review', payload = json_set("
            "json_remove(payload, '$.resume_at'),"
            " '$.resume_after', ?, '$.holds', json(?), '$.gates', json(?))"
            " WHERE run_id = ? AND kind = 'run' AND state = 'running'",
            (after, json.dumps(holds), json.dumps(gates or []), run_id),
        )
        return cur.rowcount == 1

    def interrupt(self, run_id: str, at: str) -> bool:
        """running -> queued, resuming at step ``at`` (F-WORKER WORKER-14). A resume
        point from an earlier review suspension no longer applies."""
        cur = self._conn.execute(
            "UPDATE jobs SET state = 'queued', claimed_at = NULL,"
            " payload = json_remove(json_set(payload, '$.resume_at', ?), '$.resume_after')"
            " WHERE run_id = ? AND kind = 'run' AND state = 'running'",
            (at, run_id),
        )
        return cur.rowcount == 1

    def requeue_if_released(self, run_id: str) -> bool:
        """Queue a waiting run once a lane of it is released (LANES-8): all of that lane's
        holds are resolved. A run without lanes (suspended before C-LANES) is released
        when none of its payload holds is pending (RUN-14).

        One transaction, so two decisions finishing at once can't both see the other
        still pending and leave the run waiting. True if the run was queued. A run that
        is already queued or running needs nothing: its job picks the lane up (LANES-8).
        """
        with self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            row = self._conn.execute(
                "SELECT payload FROM jobs WHERE run_id = ? AND kind = 'run'"
                " AND state = 'waiting_review'",
                (run_id,),
            ).fetchone()
            if row is None:
                return False
            waiting = self._conn.execute(
                "SELECT holds FROM run_lanes WHERE run_id = ? AND state = 'waiting'",
                (run_id,),
            ).fetchall()
            has_lanes = (
                self._conn.execute(
                    "SELECT 1 FROM run_lanes WHERE run_id = ? LIMIT 1", (run_id,)
                ).fetchone()
                is not None
            )
            if has_lanes:
                released = any(
                    self._released(run_id, [_hold(h) for h in json.loads(w["holds"])])
                    for w in waiting
                )
            else:
                payload = json.loads(row["payload"])
                released = self._released(
                    run_id,
                    [Hold("changeset", str(h)) for h in payload.get("holds") or []]
                    + [Hold("gate", str(g)) for g in payload.get("gates") or []],
                )
            if not released:
                return False
            cur = self._conn.execute(
                "UPDATE jobs SET state = 'queued', claimed_at = NULL"
                " WHERE run_id = ? AND kind = 'run' AND state = 'waiting_review'",
                (run_id,),
            )
            return cur.rowcount == 1

    def _released(self, run_id: str, holds: list[Hold]) -> bool:
        changesets = [h.ref for h in holds if h.kind == "changeset"]
        gates = [h.ref for h in holds if h.kind == "gate"]
        others = [h.ref for h in holds if h.kind not in ("changeset", "gate")]
        if changesets:
            marks = ",".join("?" for _ in changesets)
            held = self._conn.execute(
                f"SELECT 1 FROM changesets WHERE id IN ({marks})"
                f" AND state IN {HOLDING_CHANGESETS} LIMIT 1",
                changesets,
            ).fetchone()
            if held is not None:
                return False
        if gates:
            marks = ",".join("?" for _ in gates)
            open_gate = self._conn.execute(
                f"SELECT 1 FROM review_gates WHERE id IN ({marks})"
                " AND state != 'continued' LIMIT 1",
                gates,
            ).fetchone()
            if open_gate is not None:
                return False
        for ref in others:
            done = self._conn.execute(
                "SELECT 1 FROM resolved_holds WHERE run_id = ? AND ref = ?", (run_id, ref)
            ).fetchone()
            if done is None:
                return False
        return True

    def reopen(
        self, run_id: str, resume_after: str, payload: dict[str, JsonValue], workflow_hash: str
    ) -> bool:
        """failed/succeeded -> queued for a retry (LANE-RETRY-1): the job resumes after
        ``resume_after`` with ``payload`` (the old one with the retry's changes)."""
        cur = self._conn.execute(
            "UPDATE jobs SET state = 'queued', claimed_at = NULL, finished_at = NULL,"
            " error = NULL, workflow_hash = ?,"
            " payload = json_set(json_remove(?, '$.resume_at'), '$.resume_after', ?)"
            " WHERE run_id = ? AND kind = 'run' AND state IN ('failed', 'succeeded')",
            (workflow_hash, json.dumps(payload), resume_after, run_id),
        )
        return cur.rowcount == 1

    def replace_workflow(
        self, run_id: str, payload: dict[str, JsonValue], workflow_hash: str
    ) -> bool:
        """A waiting or queued run's workflow text becomes ``payload``'s (UNDO-STEP-17)."""
        cur = self._conn.execute(
            "UPDATE jobs SET workflow_hash = ?, payload = ?"
            " WHERE run_id = ? AND kind = 'run' AND state IN ('waiting_review', 'queued')",
            (workflow_hash, json.dumps(payload), run_id),
        )
        return cur.rowcount == 1

    def requeue(self, run_id: str) -> bool:
        """waiting_review -> queued, so a worker resumes the run (RUN-14)."""
        cur = self._conn.execute(
            "UPDATE jobs SET state = 'queued', claimed_at = NULL"
            " WHERE run_id = ? AND kind = 'run' AND state = 'waiting_review'",
            (run_id,),
        )
        return cur.rowcount == 1

    def finish_waiting(self, run_id: str, state: JobState, error: str | None = None) -> bool:
        """waiting_review -> a final state, once no lane waits any more (LANES-7, -9)."""
        cur = self._conn.execute(
            "UPDATE jobs SET state = ?, finished_at = ?, error = ?"
            " WHERE run_id = ? AND kind = 'run' AND state = 'waiting_review'",
            (state, _now(), error, run_id),
        )
        return cur.rowcount == 1

    def cancel_waiting(self, run_id: str, error: str | None = None) -> bool:
        cur = self._conn.execute(
            "UPDATE jobs SET state = 'cancelled', finished_at = ?, error = ?"
            " WHERE run_id = ? AND kind = 'run' AND state = 'waiting_review'",
            (_now(), error, run_id),
        )
        return cur.rowcount == 1

    def cancel_queued(self, run_id: str) -> bool:
        cur = self._conn.execute(
            "UPDATE jobs SET state = 'cancelled', finished_at = ?"
            " WHERE run_id = ? AND kind = 'run' AND state = 'queued'",
            (_now(), run_id),
        )
        return cur.rowcount == 1

    def profiles_with_jobs(self, state: JobState) -> list[str]:
        rows = self._conn.execute(
            "SELECT DISTINCT profile FROM jobs WHERE state = ? ORDER BY profile", (state,)
        ).fetchall()
        return [str(r[0]) for r in rows]

    def fail_jobs(self, profile: str, states: Iterable[JobState], error: str) -> list[Job]:
        """Fail every job of ``profile`` in ``states``; return them as they were."""
        wanted = list(states)
        marks = ",".join("?" for _ in wanted)
        rows = self._conn.execute(
            f"UPDATE jobs SET state = 'failed', error = ?, finished_at = ?"
            f" WHERE profile = ? AND state IN ({marks}) RETURNING *",
            (error, _now(), profile, *wanted),
        ).fetchall()
        return [_job(r) for r in rows]

    def mark_started(self, run_id: str) -> None:
        self._conn.execute(
            "UPDATE jobs SET started_at = COALESCE(started_at, ?)"
            " WHERE run_id = ? AND kind = 'run'",
            (_now(), run_id),
        )

    def list_runs(
        self, profile: str | None = None, limit: int = 50, workflow: str | None = None
    ) -> list[Job]:
        """Newest first; only ``workflow``'s runs when given."""
        sql, args = "SELECT * FROM jobs WHERE kind = 'run'", list[Any]()
        if profile is not None:
            sql, args = sql + " AND profile = ?", [*args, profile]
        if workflow is not None:
            sql, args = sql + " AND workflow = ?", [*args, workflow]
        rows = self._conn.execute(
            sql + " ORDER BY created_at DESC, id DESC LIMIT ?", [*args, limit]
        ).fetchall()
        return [_job(r) for r in rows]

    def unfinished_runs(self, profile: str, workflow: str | None = None) -> list[str]:
        """Run ids of ``profile`` (one workflow's when given) that are queued, running or
        waiting for review (API-7a)."""
        sql = (
            "SELECT run_id FROM jobs WHERE kind = 'run' AND profile = ?"
            " AND state IN ('queued', 'running', 'waiting_review')"
        )
        args: list[Any] = [profile]
        if workflow is not None:
            sql, args = sql + " AND workflow = ?", [*args, workflow]
        rows = self._conn.execute(sql + " ORDER BY created_at, id", args).fetchall()
        return [str(r["run_id"]) for r in rows]

    def job_for_run(self, run_id: str) -> Job | None:
        row = self._conn.execute(
            "SELECT * FROM jobs WHERE run_id = ? AND kind = 'run'", (run_id,)
        ).fetchone()
        return _job(row) if row else None

    def ended_runs_with_pending_items(self) -> list[str]:
        """Runs that have ended but still own pending review items or proposed ChangeSets:
        what a run that ended before it could close them (a crash, an older version)
        left behind."""
        tables = (
            "review_gates",
            "import_decisions",
            "cleanup_decisions",
            "prune_decisions",
            "cover_reviews",
            "choice_reviews",
            "move_conflicts",
        )
        pending = " UNION ".join(
            [
                *(f"SELECT run_id FROM {t} WHERE state = 'pending'" for t in tables),
                "SELECT run_id FROM changesets WHERE state = 'proposed'",
            ]
        )
        rows = self._conn.execute(
            f"SELECT DISTINCT j.run_id FROM jobs j JOIN ({pending}) p ON p.run_id = j.run_id"
            " WHERE j.kind = 'run' AND j.state IN ('succeeded', 'failed', 'cancelled')"
            " ORDER BY j.run_id"
        ).fetchall()
        return [str(r["run_id"]) for r in rows]

    def busy_ids(self) -> set[str]:
        """Ids of waiting items a decision job holds right now (REVIEW-QUEUE-19): decision
        rows claimed by any job but a lookup, and ChangeSets with a queued or running
        decision job. A lookup leaves the item waiting, since nobody decided it yet."""
        parts = [
            f"SELECT d.id AS id FROM {table} d LEFT JOIN jobs j ON j.id = d.claim"
            " WHERE d.state = 'pending' AND d.claim IS NOT NULL"
            " AND (j.kind IS NULL OR j.kind != 'import_lookup')"
            for table in (
                "import_decisions",
                "cleanup_decisions",
                "prune_decisions",
                "cover_reviews",
                "choice_reviews",
                "move_conflicts",
            )
        ]
        parts.append(
            "SELECT json_extract(payload, '$.changeset_id') AS id FROM jobs"
            " WHERE kind = 'review_decision' AND state IN ('queued', 'running')"
        )
        rows = self._conn.execute(" UNION ALL ".join(parts)).fetchall()
        return {str(r[0]) for r in rows if r[0] is not None}

    def jobs(self, profile: str | None = None, state: JobState | None = None) -> list[Job]:
        sql, args = "SELECT * FROM jobs WHERE 1=1", list[Any]()
        if profile is not None:
            sql, args = sql + " AND profile = ?", [*args, profile]
        if state is not None:
            sql, args = sql + " AND state = ?", [*args, state]
        rows = self._conn.execute(sql + " ORDER BY created_at, id", args).fetchall()
        return [_job(r) for r in rows]

    # -- sessions (F-SECURITY SECURITY-15) -------------------------------------

    def session_add(self, key: str, record: SessionRecord) -> None:
        self._conn.execute(
            "INSERT OR REPLACE INTO sessions (id_sha256, created_at, last_used_at, expires_at,"
            " started_by, label) VALUES (?, ?, ?, ?, ?, ?)",
            (
                key,
                record.created_at,
                record.last_used_at,
                record.expires_at,
                record.started_by,
                record.label,
            ),
        )

    def session_get(self, key: str) -> SessionRecord | None:
        row = self._conn.execute(
            "SELECT created_at, last_used_at, expires_at, started_by, label FROM sessions"
            " WHERE id_sha256 = ?",
            (key,),
        ).fetchone()
        return SessionRecord(*row) if row is not None else None

    def session_touch(self, key: str, last_used_at: float, expires_at: float) -> None:
        self._conn.execute(
            "UPDATE sessions SET last_used_at = ?, expires_at = ? WHERE id_sha256 = ?",
            (last_used_at, expires_at, key),
        )

    def session_delete(self, key: str) -> None:
        self._conn.execute("DELETE FROM sessions WHERE id_sha256 = ?", (key,))

    def sessions_delete_all(self) -> int:
        return self._conn.execute("DELETE FROM sessions").rowcount

    def sessions_purge(self, now: float) -> None:
        self._conn.execute("DELETE FROM sessions WHERE expires_at <= ?", (now,))

    # -- trust (F-SECURITY) ----------------------------------------------------

    def trust(
        self,
        sha256: str,
        path_hint: str,
        trusted_by: str,
        profile: str | None = None,
        *,
        ai_review_at: str | None = None,
    ) -> None:
        """Record an explicit user decision to trust this exact content (SECURITY-12) in
        ``profile``; ``None`` or "" trusts it in every profile (SEC-63: only ``rifferr
        trust`` without ``--profile``, which says so). ``ai_review_at``: when the content's
        AI review ran, if it had one; a note for the record only (AI-SAFETY-REVIEW-13)."""
        self._conn.execute(
            "INSERT INTO trusted_files (sha256, profile, path_hint, trusted_at, trusted_by,"
            " ai_review_at) VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT (sha256, profile) DO UPDATE"
            " SET path_hint = excluded.path_hint, trusted_at = excluded.trusted_at,"
            " trusted_by = excluded.trusted_by, ai_review_at = excluded.ai_review_at",
            (sha256, profile or "", path_hint, _now(), trusted_by, ai_review_at),
        )

    def trust_record(self, sha256: str, profile: str) -> dict[str, str | None] | None:
        """The trust row for this content in exactly ``profile`` ("" for every profile)."""
        row = self._conn.execute(
            "SELECT path_hint, trusted_at, trusted_by, ai_review_at FROM trusted_files"
            " WHERE sha256 = ? AND profile = ?",
            (sha256, profile),
        ).fetchone()
        return dict(row) if row is not None else None

    def is_trusted(self, sha256: str, profile: str | None = None) -> bool:
        """Whether this content is trusted in ``profile``: trusted there or in every
        profile (SEC-63); "" asks for every-profile trust only. Every trust *decision*
        passes a profile; ``None`` only asks whether any trust row exists for the content."""
        if profile is None:
            sql, args = "SELECT 1 FROM trusted_files WHERE sha256 = ?", (sha256,)
        else:
            sql = "SELECT 1 FROM trusted_files WHERE sha256 = ? AND profile IN ('', ?)"
            args = (sha256, profile)
        return self._conn.execute(sql, args).fetchone() is not None

    # -- events ----------------------------------------------------------------

    def append_event(self, event: Event) -> None:
        (problem,) = self.append_events([event])
        if problem is not None:
            raise ValueError(problem)

    def append_events(self, events: Sequence[Event]) -> list[str | None]:
        """Append ``events`` in one transaction (one commit for a burst of log lines).
        Each must be its stream's next seq; one that isn't is left out and the reason
        returned in its place (``None`` = stored), so the rest are still kept."""
        problems: list[str | None] = []
        last: dict[str, int] = {}
        with self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            for event in events:
                if event.run_id not in last:
                    last[event.run_id] = self.last_seq(event.run_id)
                expected = last[event.run_id] + 1
                if event.seq != expected:
                    problems.append(f"run {event.run_id}: expected seq {expected}, got {event.seq}")
                    continue
                self._conn.execute(
                    "INSERT INTO events (run_id, seq, ts, type, step_id, data)"
                    " VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        event.run_id,
                        event.seq,
                        event.ts.isoformat(),
                        event.type,
                        event.step_id,
                        json.dumps(event.data),
                    ),
                )
                last[event.run_id] = event.seq
                problems.append(None)
        return problems

    def append_next(
        self, stream: str, type_: str, data: dict[str, JsonValue], step_id: str | None = None
    ) -> Event:
        """Append an event with the next seq of ``stream``, chosen inside the write
        transaction, so the server can share a stream with a worker (F-TRIGGERS)."""
        with self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            event = Event(
                seq=self.last_seq(stream) + 1,
                ts=datetime.now(UTC),
                run_id=stream,
                type=type_,
                step_id=step_id,
                data=data,
            )
            self._conn.execute(
                "INSERT INTO events (run_id, seq, ts, type, step_id, data)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (stream, event.seq, event.ts.isoformat(), type_, step_id, json.dumps(data)),
            )
        return event

    def last_seq(self, run_id: str) -> int:
        row = self._conn.execute(
            "SELECT COALESCE(MAX(seq), 0) FROM events WHERE run_id = ?", (run_id,)
        ).fetchone()
        return int(row[0])

    def events_since(
        self,
        run_id: str,
        seq: int,
        types: Collection[str] | None = None,
        *,
        limit: int | None = None,
    ) -> list[Event]:
        if types is not None:
            wanted = list(types)
            if not wanted:
                return []
            marks = ",".join("?" for _ in wanted)
            # Omit ORDER BY seq in SQL so SQLite always uses events_run_type_seq instead
            # of scanning the full (run_id, seq) primary key to avoid a tiny sort.
            rows = self._conn.execute(
                f"SELECT * FROM events WHERE run_id = ? AND type IN ({marks}) AND seq > ?",
                (run_id, *wanted, seq),
            ).fetchall()
            rows.sort(key=lambda r: int(r["seq"]))
            if limit is not None:
                rows = rows[:limit]
        elif limit is not None:
            rows = self._conn.execute(
                "SELECT * FROM events WHERE run_id = ? AND seq > ? ORDER BY seq LIMIT ?",
                (run_id, seq, limit),
            ).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT * FROM events WHERE run_id = ? AND seq > ? ORDER BY seq", (run_id, seq)
            ).fetchall()
        return [
            Event(
                seq=r["seq"],
                ts=datetime.fromisoformat(r["ts"]),
                run_id=r["run_id"],
                type=r["type"],
                step_id=r["step_id"],
                data=json.loads(r["data"]),
            )
            for r in rows
        ]


class AppChangeSets:
    """``ChangeSetStore`` backed by the ``changesets`` tables (CHANGESET-5)."""

    def __init__(self, db: AppDB) -> None:
        self.db = db

    @property
    def _conn(self) -> sqlite3.Connection:
        return self.db._conn  # pyright: ignore[reportPrivateUsage]

    def add(self, changeset: ChangeSet) -> None:
        self._conn.execute(
            "INSERT INTO changesets (id, profile, run_id, step_id, state, body, created_at)"
            " VALUES (?, ?, ?, ?, 'proposed', ?, ?)",
            (
                changeset.id,
                changeset.profile,
                changeset.run_id,
                changeset.step_id,
                changeset.model_dump_json(),
                changeset.created_at.isoformat(),
            ),
        )

    def get(self, changeset_id: str) -> StoredChangeSet | None:
        row = self._conn.execute(
            "SELECT * FROM changesets WHERE id = ?", (changeset_id,)
        ).fetchone()
        return self._stored(row) if row else None

    def waiting_moves(self, profile: str) -> list[StoredChangeSet]:
        """The profile's proposed FileChangeSets that can be planned again
        (LIBRARY-MOVE-19), oldest first."""
        rows = self._conn.execute(
            "SELECT * FROM changesets WHERE profile = ? AND state = 'proposed'"
            " AND json_extract(body, '$.replan') IS NOT NULL ORDER BY created_at",
            (profile,),
        ).fetchall()
        return self._stored_many(rows)

    def update_proposed(self, changeset: ChangeSet) -> bool:
        """Replace the body of a ChangeSet that is still ``proposed`` (LIBRARY-MOVE-19).
        False, with nothing changed, once it was decided."""
        with self._conn:
            cur = self._conn.execute(
                "UPDATE changesets SET body = ? WHERE id = ? AND state = 'proposed'",
                (changeset.model_dump_json(), changeset.id),
            )
        return cur.rowcount == 1

    def set_state(
        self,
        changeset_id: str,
        state: ChangeSetState,
        *,
        resolved_by: str | None = None,
        decisions: dict[int, bool] | None = None,
    ) -> None:
        with self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            cur = self._conn.execute(
                "UPDATE changesets SET state = ?, resolved_at = ?,"
                " resolved_by = COALESCE(?, resolved_by) WHERE id = ?",
                (state, None if state == "proposed" else _now(), resolved_by, changeset_id),
            )
            if cur.rowcount != 1:
                raise KeyError(changeset_id)
            if decisions is not None:
                self._conn.execute(
                    "DELETE FROM changeset_decisions WHERE changeset_id = ?", (changeset_id,)
                )
                self._conn.executemany(
                    "INSERT INTO changeset_decisions (changeset_id, idx, accepted)"
                    " VALUES (?, ?, ?)",
                    [(changeset_id, i, int(ok)) for i, ok in sorted(decisions.items())],
                )

    def replace(self, old_id: str, new: ChangeSet | None, *, resolved_by: str) -> bool:
        """Reject ``old_id`` and put ``new`` (if any) in its place among the holds of its
        waiting run, in one transaction (REVIEW-QUEUE-5). False, with nothing changed,
        if ``old_id`` no longer waits for a decision."""
        with self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            row = self._conn.execute(
                "SELECT run_id FROM changesets WHERE id = ? AND state = 'conflicted'", (old_id,)
            ).fetchone()
            if row is None:
                return False
            if new is not None:
                self._conn.execute(
                    "INSERT INTO changesets (id, profile, run_id, step_id, state, body,"
                    " created_at) VALUES (?, ?, ?, ?, 'proposed', ?, ?)",
                    (
                        new.id,
                        new.profile,
                        new.run_id,
                        new.step_id,
                        new.model_dump_json(),
                        new.created_at.isoformat(),
                    ),
                )
            self._conn.execute(
                "UPDATE changesets SET state = 'rejected', resolved_at = ?, resolved_by = ?"
                " WHERE id = ?",
                (_now(), resolved_by, old_id),
            )
            run_id = row["run_id"]
            job = self._conn.execute(
                "SELECT id, payload FROM jobs WHERE run_id = ? AND kind = 'run'"
                " AND state = 'waiting_review'",
                (run_id,),
            ).fetchone()
            if job is not None and new is not None:
                payload = json.loads(job["payload"])
                holds = [str(h) for h in payload.get("holds") or []]
                payload["holds"] = [new.id if h == old_id else h for h in holds]
                self._conn.execute(
                    "UPDATE jobs SET payload = ? WHERE id = ?", (json.dumps(payload), job["id"])
                )
            if new is not None:  # the lane that waited for the old one waits for the new
                lanes = self._conn.execute(
                    "SELECT key, holds FROM run_lanes WHERE run_id = ? AND state = 'waiting'",
                    (run_id,),
                ).fetchall()
                for lane in lanes:
                    holds = json.loads(lane["holds"])
                    if any(h.get("ref") == old_id for h in holds):
                        swapped = [
                            {**h, "ref": new.id} if h.get("ref") == old_id else h for h in holds
                        ]
                        self._conn.execute(
                            "UPDATE run_lanes SET holds = ?, updated_at = ?"
                            " WHERE run_id = ? AND key = ?",
                            (json.dumps(swapped), _now(), run_id, lane["key"]),
                        )
            return True

    def set_note(self, changeset_id: str, note: str | None) -> None:
        """The reviewer's note on the decision (REVIEW-QUEUE-9)."""
        self._conn.execute("UPDATE changesets SET note = ? WHERE id = ?", (note, changeset_id))

    def note(self, changeset_id: str) -> str | None:
        row = self._conn.execute(
            "SELECT note FROM changesets WHERE id = ?", (changeset_id,)
        ).fetchone()
        return str(row["note"]) if row and row["note"] is not None else None

    def waiting(
        self, profile: str | None = None, run_id: str | None = None
    ) -> list[StoredChangeSet]:
        """ChangeSets of runs that wait for a decision (proposed or conflicted), oldest
        first (REVIEW-QUEUE-1).

        A proposed ChangeSet waits only once its run holds on it: a lane hold (LANES-5) or,
        for a run suspended before C-LANES, the job's ``holds``. One its step is about to
        apply on its own is proposed for a moment too, and never listed.
        """
        sql = (
            "SELECT * FROM changesets WHERE run_id IS NOT NULL"
            f" AND state IN {HOLDING_CHANGESETS} AND (state != 'proposed' OR EXISTS ("
            "SELECT 1 FROM run_lanes AS l, json_each(l.holds) AS h"
            " WHERE l.run_id = changesets.run_id"
            " AND json_extract(h.value, '$.ref') = changesets.id) OR EXISTS ("
            "SELECT 1 FROM jobs AS j, json_each(j.payload, '$.holds') AS h"
            " WHERE j.run_id = changesets.run_id AND j.kind = 'run'"
            " AND h.value = changesets.id))"
        )
        args: list[Any] = []
        if profile is not None:
            sql, args = sql + " AND profile = ?", [*args, profile]
        if run_id is not None:
            sql, args = sql + " AND run_id = ?", [*args, run_id]
        rows = self._conn.execute(sql + " ORDER BY created_at, id", args).fetchall()
        return self._stored_many(rows)

    def manual(self, profile: str, source_name: str, limit: int) -> list[StoredChangeSet]:
        """The profile's ChangeSets without a run from source ``manual`` / ``source_name``,
        newest first (TAG-GRID-11)."""
        rows = self._conn.execute(
            "SELECT * FROM changesets WHERE profile = ? AND run_id IS NULL"
            " AND json_extract(body, '$.source.kind') = 'manual'"
            " AND json_extract(body, '$.source.name') = ?"
            " ORDER BY created_at DESC, id DESC LIMIT ?",
            (profile, source_name, limit),
        ).fetchall()
        return self._stored_many(rows)

    def for_run(self, run_id: str, state: ChangeSetState | None = None) -> list[StoredChangeSet]:
        sql, args = "SELECT * FROM changesets WHERE run_id = ?", [run_id]
        if state is not None:
            sql, args = sql + " AND state = ?", [*args, state]
        rows = self._conn.execute(sql + " ORDER BY created_at, id", args).fetchall()
        return self._stored_many(rows)

    def for_run_page(
        self,
        run_id: str,
        *,
        state: ChangeSetState | None = None,
        step_id: str | None = None,
        offset: int = 0,
        limit: int = 50,
    ) -> tuple[int, list[StoredChangeSet]]:
        """Total count and one page of a run's ChangeSets, oldest first (LIBRARY-HUB-16)."""
        where, args = "WHERE run_id = ?", list[Any]([run_id])
        if state is not None:
            where, args = where + " AND state = ?", [*args, state]
        if step_id is not None:
            where, args = where + " AND step_id = ?", [*args, step_id]
        total_row = self._conn.execute(
            f"SELECT COUNT(*) FROM changesets {where}", args
        ).fetchone()
        total = int(total_row[0])
        if total == 0 or offset >= total:
            return total, []
        rows = self._conn.execute(
            f"SELECT * FROM changesets {where} ORDER BY created_at, id LIMIT ? OFFSET ?",
            [*args, limit, offset],
        ).fetchall()
        return total, self._stored_many(rows)

    def _stored_many(self, rows: list[sqlite3.Row]) -> list[StoredChangeSet]:
        if not rows:
            return []
        ids = [str(r["id"]) for r in rows]
        by_id: dict[str, dict[int, bool]] = {}
        chunk = 500
        for start in range(0, len(ids), chunk):
            part = ids[start : start + chunk]
            marks = ",".join("?" for _ in part)
            for d in self._conn.execute(
                "SELECT changeset_id, idx, accepted FROM changeset_decisions"
                f" WHERE changeset_id IN ({marks})",
                part,
            ):
                by_id.setdefault(str(d["changeset_id"]), {})[int(d["idx"])] = bool(d["accepted"])
        return [
            StoredChangeSet(
                ChangeSet.model_validate_json(row["body"]),
                row["state"],
                row["resolved_by"],
                by_id.get(str(row["id"]), {}),
            )
            for row in rows
        ]

    def _stored(self, row: sqlite3.Row) -> StoredChangeSet:
        return self._stored_many([row])[0]


class GateResolvedError(ValueError):
    """The gate was already decided or cancelled (REVIEW-6: ``409 already_resolved``)."""

    def __init__(self, gate_id: str, state: str) -> None:
        self.gate_id, self.state = gate_id, state
        super().__init__(f"review gate {gate_id} is already {state}")


class GateAlbumsError(ValueError):
    """Albums named in a gate decision that can't be decided on their own (DASHBOARD-11)."""


class AppReviewGates:
    """``GateStore`` backed by the ``review_gates`` table (S-REVIEW)."""

    def __init__(self, db: AppDB) -> None:
        self.db = db

    @property
    def _conn(self) -> sqlite3.Connection:
        return self.db._conn  # pyright: ignore[reportPrivateUsage]

    def add(self, gate: ReviewGate) -> None:
        self._conn.execute(
            "INSERT INTO review_gates (id, profile, run_id, step_id, state, body, created_at,"
            " deadline) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                gate.id,
                gate.profile,
                gate.run_id,
                gate.step_id,
                gate.state,
                gate.model_dump_json(),
                gate.created_at.isoformat(),
                _utc(gate.deadline) if gate.deadline is not None else None,
            ),
        )

    def get(self, gate_id: str) -> ReviewGate | None:
        row = self._conn.execute("SELECT * FROM review_gates WHERE id = ?", (gate_id,)).fetchone()
        return self._gate(row) if row else None

    def for_run(self, run_id: str, state: GateState | None = None) -> list[ReviewGate]:
        sql, args = "SELECT * FROM review_gates WHERE run_id = ?", [run_id]
        if state is not None:
            sql, args = sql + " AND state = ?", [*args, state]
        rows = self._conn.execute(sql + " ORDER BY created_at, id", args).fetchall()
        return [self._gate(r) for r in rows]

    def pending(self, profile: str | None = None, run_id: str | None = None) -> list[ReviewGate]:
        """Pending gates, oldest first (REVIEW-QUEUE-1)."""
        sql, args = "SELECT * FROM review_gates WHERE state = 'pending'", list[Any]()
        if profile is not None:
            sql, args = sql + " AND profile = ?", [*args, profile]
        if run_id is not None:
            sql, args = sql + " AND run_id = ?", [*args, run_id]
        rows = self._conn.execute(sql + " ORDER BY created_at, id", args).fetchall()
        return [self._gate(r) for r in rows]

    def overdue(self, now: datetime) -> list[ReviewGate]:
        """Pending gates whose deadline has passed (REVIEW-9), oldest deadline first."""
        rows = self._conn.execute(
            "SELECT * FROM review_gates WHERE state = 'pending' AND deadline IS NOT NULL"
            " AND deadline <= ? ORDER BY deadline, id",
            (_utc(now),),
        ).fetchall()
        return [self._gate(r) for r in rows]

    def next_deadline(self) -> datetime | None:
        row = self._conn.execute(
            "SELECT MIN(deadline) FROM review_gates WHERE state = 'pending'"
            " AND deadline IS NOT NULL"
        ).fetchone()
        return datetime.fromisoformat(row[0]) if row and row[0] else None

    def decide(
        self, gate_id: str, state: GateState, *, by: str | None, note: str | None = None
    ) -> ReviewGate:
        """pending -> ``state``, exactly once (REVIEW-6). Raises ``KeyError`` for an
        unknown gate and ``GateResolvedError`` if it was already decided."""
        cur = self._conn.execute(
            "UPDATE review_gates SET state = ?, decided_at = ?, decided_by = ?, note = ?"
            " WHERE id = ? AND state = 'pending'",
            (state, _now(), by, note, gate_id),
        )
        gate = self.get(gate_id)
        if gate is None:
            raise KeyError(gate_id)
        if cur.rowcount != 1:
            raise GateResolvedError(gate_id, gate.state)
        return gate

    def set_edits(self, gate_id: str, edits: Sequence[HeldEdit]) -> ReviewGate:
        """Replace a pending gate's held edits (REVIEW-14). Raises ``KeyError`` for an
        unknown gate and ``GateResolvedError`` once it isn't pending."""
        body = json.dumps([e.model_dump(mode="json") for e in edits])
        cur = self._conn.execute(
            "UPDATE review_gates SET edits = ? WHERE id = ? AND state = 'pending'",
            (body, gate_id),
        )
        gate = self.get(gate_id)
        if gate is None:
            raise KeyError(gate_id)
        if cur.rowcount != 1:
            raise GateResolvedError(gate_id, gate.state)
        return gate

    def decide_albums(
        self, gate_id: str, albums: Iterable[str], state: Literal["continued", "rejected"]
    ) -> ReviewGate:
        """Record a decision for some of a pending gate's albums (DASHBOARD-11). Raises
        ``KeyError`` for an unknown gate, ``GateResolvedError`` when it isn't pending,
        and ``ValueError`` for an album that isn't the gate's or was already decided."""
        with self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            row = self._conn.execute(
                "SELECT * FROM review_gates WHERE id = ?", (gate_id,)
            ).fetchone()
            if row is None:
                raise KeyError(gate_id)
            gate = self._gate(row)
            if gate.state != "pending":
                raise GateResolvedError(gate_id, gate.state)
            decisions = dict(gate.album_decisions)
            known = {a.target.id for a in gate.albums}
            for album in albums:
                if album not in known:
                    raise ValueError(f"album {album} is not at gate {gate_id}")
                if album in decisions:
                    raise ValueError(f"album {album} is already {decisions[album]}")
                decisions[album] = state
            self._conn.execute(
                "UPDATE review_gates SET album_decisions = ? WHERE id = ?",
                (json.dumps(decisions), gate_id),
            )
        return gate.model_copy(update={"album_decisions": decisions})

    def cancel(self, gate_id: str) -> bool:
        """Cancel one pending gate (its albums' lanes ended another way)."""
        cur = self._conn.execute(
            "UPDATE review_gates SET state = 'cancelled', decided_at = ?"
            " WHERE id = ? AND state = 'pending'",
            (_now(), gate_id),
        )
        return cur.rowcount == 1

    def cancel_for_run(self, run_id: str) -> list[str]:
        """Cancel the run's pending gates (REVIEW-10). Returns their ids."""
        rows = self._conn.execute(
            "UPDATE review_gates SET state = 'cancelled', decided_at = ?"
            " WHERE run_id = ? AND state = 'pending' RETURNING id",
            (_now(), run_id),
        ).fetchall()
        return [str(r["id"]) for r in rows]

    def _gate(self, row: sqlite3.Row) -> ReviewGate:
        body = ReviewGate.model_validate_json(row["body"])
        decided = row["decided_at"]
        return body.model_copy(
            update={
                "state": row["state"],
                "decided_at": datetime.fromisoformat(decided) if decided else None,
                "decided_by": row["decided_by"],
                "note": row["note"],
                "album_decisions": json.loads(row["album_decisions"] or "{}"),
                "edits": [HeldEdit.model_validate(e) for e in json.loads(row["edits"] or "[]")],
            }
        )


def _utc(when: datetime) -> str:
    """ISO text in UTC, so deadlines compare as strings."""
    return when.astimezone(UTC).isoformat()


class ImportResolvedError(ValueError):
    """The import decision isn't pending any more (IMPORT-UI-8: decided once)."""

    def __init__(self, decision_id: str, state: str) -> None:
        super().__init__(f"import decision {decision_id} is already {state}")
        self.decision_id = decision_id
        self.state = state


class ImportBusyError(ValueError):
    """A job is applying or looking up the decision right now."""

    def __init__(self, decision_id: str) -> None:
        super().__init__(f"import decision {decision_id} is being worked on; try again shortly")
        self.decision_id = decision_id


class AppImportDecisions:
    """``ImportDecisionStore`` backed by the ``import_decisions`` table (F-IMPORT-UI)."""

    def __init__(self, db: AppDB) -> None:
        self.db = db

    @property
    def _conn(self) -> sqlite3.Connection:
        return self.db._conn  # pyright: ignore[reportPrivateUsage]

    def add(self, decision: ImportDecision) -> None:
        self._conn.execute(
            "INSERT INTO import_decisions (id, profile, run_id, step_id, state, body,"
            " created_at, deadline) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                decision.id,
                decision.profile,
                decision.run_id,
                decision.step_id,
                decision.state,
                decision.model_dump_json(),
                decision.created_at.isoformat(),
                _utc(decision.deadline) if decision.deadline is not None else None,
            ),
        )

    def save(self, decision: ImportDecision) -> None:
        self._conn.execute(
            "UPDATE import_decisions SET state = ?, body = ? WHERE id = ?",
            (decision.state, decision.model_dump_json(), decision.id),
        )

    def get(self, decision_id: str) -> ImportDecision | None:
        row = self._conn.execute(
            "SELECT body FROM import_decisions WHERE id = ?", (decision_id,)
        ).fetchone()
        return ImportDecision.model_validate_json(row["body"]) if row else None

    def claimed(self, decision_id: str) -> bool:
        row = self._conn.execute(
            "SELECT claim FROM import_decisions WHERE id = ?", (decision_id,)
        ).fetchone()
        return row is not None and row["claim"] is not None

    def for_run(
        self, run_id: str, state: ImportDecisionState | None = None
    ) -> list[ImportDecision]:
        sql, args = "SELECT body FROM import_decisions WHERE run_id = ?", [run_id]
        if state is not None:
            sql, args = sql + " AND state = ?", [*args, state]
        rows = self._conn.execute(sql + " ORDER BY created_at, id", args).fetchall()
        return [ImportDecision.model_validate_json(r["body"]) for r in rows]

    def pending(
        self, profile: str | None = None, run_id: str | None = None
    ) -> list[ImportDecision]:
        """Pending decisions, oldest first (IMPORT-UI-7)."""
        sql, args = "SELECT body FROM import_decisions WHERE state = 'pending'", list[Any]()
        if profile is not None:
            sql, args = sql + " AND profile = ?", [*args, profile]
        if run_id is not None:
            sql, args = sql + " AND run_id = ?", [*args, run_id]
        rows = self._conn.execute(sql + " ORDER BY created_at, id", args).fetchall()
        return [ImportDecision.model_validate_json(r["body"]) for r in rows]

    def overdue(self, now: datetime) -> list[ImportDecision]:
        """Pending, unclaimed decisions whose deadline passed (IMPORT-UI-10)."""
        rows = self._conn.execute(
            "SELECT body FROM import_decisions WHERE state = 'pending' AND claim IS NULL"
            " AND deadline IS NOT NULL AND deadline <= ? ORDER BY deadline, id",
            (_utc(now),),
        ).fetchall()
        return [ImportDecision.model_validate_json(r["body"]) for r in rows]

    def next_deadline(self) -> datetime | None:
        row = self._conn.execute(
            "SELECT MIN(deadline) FROM import_decisions WHERE state = 'pending'"
            " AND deadline IS NOT NULL"
        ).fetchone()
        return datetime.fromisoformat(row[0]) if row and row[0] else None

    def claim(self, decision_id: str, job: str) -> ImportDecision:
        """Reserve a pending decision for one job. Raises ``KeyError`` (unknown),
        ``ImportResolvedError`` (not pending) or ``ImportBusyError`` (claimed)."""
        cur = self._conn.execute(
            "UPDATE import_decisions SET claim = ? WHERE id = ? AND state = 'pending'"
            " AND claim IS NULL",
            (job, decision_id),
        )
        decision = self.get(decision_id)
        if decision is None:
            raise KeyError(decision_id)
        if cur.rowcount != 1:
            if decision.state != "pending":
                raise ImportResolvedError(decision_id, decision.state)
            raise ImportBusyError(decision_id)
        return decision

    def set_claim(self, decision_id: str, job: str) -> None:
        """Hand a claim over to the job id it was reserved for."""
        self._conn.execute(
            "UPDATE import_decisions SET claim = ? WHERE id = ? AND claim IS NOT NULL",
            (job, decision_id),
        )

    def release(self, decision: ImportDecision) -> None:
        """Save ``decision`` and drop the claim (it stays pending, IMPORT-UI-13)."""
        self._conn.execute(
            "UPDATE import_decisions SET state = ?, body = ?, claim = NULL WHERE id = ?",
            (decision.state, decision.model_dump_json(), decision.id),
        )

    def cancel_for_run(self, run_id: str) -> list[str]:
        """Cancel the run's pending decisions (IMPORT-UI-14). Returns their ids."""
        cancelled: list[str] = []
        for decision in self.pending(run_id=run_id):
            decision.state = "cancelled"
            self.release(decision)
            cancelled.append(decision.id)
        return cancelled


class AppCoverReviews:
    """``CoverReviewStore`` backed by the ``cover_reviews`` table (COVERS-SEARCH-14)."""

    def __init__(self, db: AppDB) -> None:
        self.db = db

    @property
    def _conn(self) -> sqlite3.Connection:
        return self.db._conn  # pyright: ignore[reportPrivateUsage]

    def add(self, review: CoverReview) -> None:
        self._conn.execute(
            "INSERT INTO cover_reviews (id, profile, run_id, step_id, album_id, state, body,"
            " created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                review.id,
                review.profile,
                review.run_id,
                review.step_id,
                review.album_id,
                review.state,
                review.model_dump_json(),
                review.created_at.isoformat(),
            ),
        )

    def get(self, review_id: str) -> CoverReview | None:
        row = self._conn.execute(
            "SELECT body FROM cover_reviews WHERE id = ?", (review_id,)
        ).fetchone()
        return CoverReview.model_validate_json(row["body"]) if row else None

    def pending(self, profile: str | None = None, run_id: str | None = None) -> list[CoverReview]:
        """Pending reviews, oldest first."""
        sql, args = "SELECT body FROM cover_reviews WHERE state = 'pending'", list[Any]()
        if profile is not None:
            sql, args = sql + " AND profile = ?", [*args, profile]
        if run_id is not None:
            sql, args = sql + " AND run_id = ?", [*args, run_id]
        rows = self._conn.execute(sql + " ORDER BY created_at, id", args).fetchall()
        return [CoverReview.model_validate_json(r["body"]) for r in rows]

    def claim(self, review_id: str, job: str) -> CoverReview:
        """Reserve a pending review for one decision. Raises ``KeyError`` (unknown),
        ``CoverResolvedError`` (not pending) or ``CoverBusyError`` (claimed)."""
        cur = self._conn.execute(
            "UPDATE cover_reviews SET claim = ? WHERE id = ? AND state = 'pending'"
            " AND claim IS NULL",
            (job, review_id),
        )
        review = self.get(review_id)
        if review is None:
            raise KeyError(review_id)
        if cur.rowcount != 1:
            if review.state != "pending":
                raise CoverResolvedError(review_id, review.state)
            raise CoverBusyError(review_id)
        return review

    def set_claim(self, review_id: str, job: str | None) -> None:
        self._conn.execute("UPDATE cover_reviews SET claim = ? WHERE id = ?", (job, review_id))

    def release(self, review: CoverReview) -> None:
        """Save ``review`` and drop the claim."""
        self._conn.execute(
            "UPDATE cover_reviews SET state = ?, body = ?, claim = NULL WHERE id = ?",
            (review.state, review.model_dump_json(), review.id),
        )

    def cancel_for_run(self, run_id: str) -> list[str]:
        """Cancel the run's pending reviews (a cancelled or finished run). Returns ids."""
        cancelled: list[str] = []
        for review in self.pending(run_id=run_id):
            review.state = "cancelled"
            self.release(review)
            cancelled.append(review.id)
        return cancelled


class CoverResolvedError(ValueError):
    """The cover review isn't pending any more (COVERS-SEARCH-21: decided once)."""

    def __init__(self, review_id: str, state: str) -> None:
        super().__init__(f"cover review {review_id} is already {state}")
        self.review_id = review_id
        self.state = state


class CoverBusyError(ValueError):
    """A job is applying a choice for this review right now."""

    def __init__(self, review_id: str) -> None:
        super().__init__(f"cover review {review_id} is being decided; try again shortly")
        self.review_id = review_id


class AppChoiceReviews:
    """``ChoiceReviewStore`` backed by the ``choice_reviews`` table (TAGS-CHOOSE-3)."""

    def __init__(self, db: AppDB) -> None:
        self.db = db

    @property
    def _conn(self) -> sqlite3.Connection:
        return self.db._conn  # pyright: ignore[reportPrivateUsage]

    def add(self, review: ChoiceReview) -> None:
        self._conn.execute(
            "INSERT INTO choice_reviews (id, profile, run_id, step_id, album_id, state, body,"
            " created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                review.id,
                review.profile,
                review.run_id,
                review.step_id,
                review.album_id,
                review.state,
                review.model_dump_json(),
                review.created_at.isoformat(),
            ),
        )

    def get(self, review_id: str) -> ChoiceReview | None:
        row = self._conn.execute(
            "SELECT body FROM choice_reviews WHERE id = ?", (review_id,)
        ).fetchone()
        return ChoiceReview.model_validate_json(row["body"]) if row else None

    def pending(self, profile: str | None = None, run_id: str | None = None) -> list[ChoiceReview]:
        """Pending reviews, oldest first."""
        sql, args = "SELECT body FROM choice_reviews WHERE state = 'pending'", list[Any]()
        if profile is not None:
            sql, args = sql + " AND profile = ?", [*args, profile]
        if run_id is not None:
            sql, args = sql + " AND run_id = ?", [*args, run_id]
        rows = self._conn.execute(sql + " ORDER BY created_at, id", args).fetchall()
        return [ChoiceReview.model_validate_json(r["body"]) for r in rows]

    def pending_unclaimed(self, profile: str) -> list[ChoiceReview]:
        """Pending reviews of ``profile`` not currently claimed by a decision job."""
        rows = self._conn.execute(
            "SELECT body FROM choice_reviews WHERE state = 'pending' AND claim IS NULL"
            " AND profile = ? ORDER BY created_at, id",
            (profile,),
        ).fetchall()
        return [ChoiceReview.model_validate_json(r["body"]) for r in rows]

    def update_pending(self, review: ChoiceReview) -> bool:
        """Replace a pending, unclaimed review's body (live memory/variant refresh).
        False if the review was claimed or decided meanwhile."""
        cur = self._conn.execute(
            "UPDATE choice_reviews SET body = ? WHERE id = ? AND state = 'pending'"
            " AND claim IS NULL",
            (review.model_dump_json(), review.id),
        )
        return cur.rowcount == 1

    def chosen(self, run_id: str, album_id: str | None = None) -> list[ChoiceReview]:
        """The run's reviews (or one album's) that were decided with ``choose``."""
        sql, args = (
            "SELECT body FROM choice_reviews WHERE state = 'chosen' AND run_id = ?",
            [run_id],
        )
        if album_id is not None:
            sql, args = sql + " AND album_id = ?", [*args, album_id]
        rows = self._conn.execute(sql + " ORDER BY created_at, id", args).fetchall()
        return [ChoiceReview.model_validate_json(r["body"]) for r in rows]

    def pending_variant_renames(
        self,
        profile: str,
        *,
        run_id: str | None = None,
        album_id: str | None = None,
        move_step_id: str | None = None,
    ) -> list[ChoiceReview]:
        """Chosen artist-variant reviews whose deferred library rename is still ``pending``
        on an open lane of an unfinished run (ARTIST-VARIANTS-12h)."""
        sql = (
            "SELECT c.body FROM choice_reviews AS c"
            " JOIN run_lanes AS l ON l.run_id = c.run_id AND l.key = c.album_id"
            " JOIN jobs AS j ON j.run_id = c.run_id AND j.kind = 'run'"
            " WHERE c.state = 'chosen' AND c.profile = ?"
            " AND json_extract(c.body, '$.variant_rename_state') = 'pending'"
            " AND l.state IN ('active', 'waiting')"
            " AND j.state IN ('queued', 'running', 'waiting_review')"
        )
        args: list[Any] = [profile]
        if run_id is not None:
            sql, args = sql + " AND c.run_id = ?", [*args, run_id]
        if album_id is not None:
            sql, args = sql + " AND c.album_id = ?", [*args, album_id]
        if move_step_id is not None:
            sql, args = (
                sql + " AND json_extract(c.body, '$.variant_rename_step_id') = ?",
                [*args, move_step_id],
            )
        rows = self._conn.execute(sql + " ORDER BY c.created_at, c.id", args).fetchall()
        return [ChoiceReview.model_validate_json(r["body"]) for r in rows]

    def for_variant_rename_changeset(self, changeset_id: str) -> list[ChoiceReview]:
        """Chosen reviews whose deferred library rename was applied with ``changeset_id``
        (LIBRARY-MOVE-20 unified undo)."""
        rows = self._conn.execute(
            "SELECT body FROM choice_reviews WHERE state = 'chosen'"
            " AND json_extract(body, '$.variant_rename_changeset_id') = ?"
            " ORDER BY created_at, id",
            (changeset_id,),
        ).fetchall()
        return [ChoiceReview.model_validate_json(r["body"]) for r in rows]

    def drop_pending_variant_renames(
        self,
        run_id: str,
        album_ids: Iterable[str] | None = None,
        *,
        move_step_id: str | None = None,
    ) -> int:
        """Mark pending deferred library renames of ``run_id`` (optionally limited to
        ``album_ids`` / ``move_step_id``) as ``dropped`` (ARTIST-VARIANTS-12h)."""
        wanted = set(album_ids) if album_ids is not None else None
        dropped = 0
        for review in self.chosen(run_id):
            if review.variant_rename_state != "pending":
                continue
            if wanted is not None and review.album_id not in wanted:
                continue
            if move_step_id is not None and review.variant_rename_step_id != move_step_id:
                continue
            review.variant_rename_state = "dropped"
            self.release(review)
            dropped += 1
        return dropped

    def claim(self, review_id: str, job: str) -> ChoiceReview:
        """Reserve a pending review for one decision. Raises ``KeyError`` (unknown),
        ``ChoiceResolvedError`` (not pending) or ``ChoiceBusyError`` (claimed)."""
        cur = self._conn.execute(
            "UPDATE choice_reviews SET claim = ? WHERE id = ? AND state = 'pending'"
            " AND claim IS NULL",
            (job, review_id),
        )
        review = self.get(review_id)
        if review is None:
            raise KeyError(review_id)
        if cur.rowcount != 1:
            if review.state != "pending":
                raise ChoiceResolvedError(review_id, review.state)
            raise ChoiceBusyError(review_id)
        return review

    def set_claim(self, review_id: str, job: str | None) -> None:
        self._conn.execute("UPDATE choice_reviews SET claim = ? WHERE id = ?", (job, review_id))

    def store_ai(self, review_id: str, ai: ChoiceAI) -> ChoiceReview:
        """Store AI suggestions on a pending, unclaimed review (AI-SUGGEST-9); a suggested
        rule that isn't offered becomes an extra option. Raises like ``claim``."""
        with self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            review = self.get(review_id)
            if review is None:
                raise KeyError(review_id)
            if review.state != "pending":
                raise ChoiceResolvedError(review_id, review.state)
            row = self._conn.execute(
                "SELECT claim FROM choice_reviews WHERE id = ?", (review_id,)
            ).fetchone()
            if row["claim"] is not None:
                raise ChoiceBusyError(review_id)
            updated = with_ai(review, ai)
            self._conn.execute(
                "UPDATE choice_reviews SET body = ? WHERE id = ?",
                (updated.model_dump_json(), review_id),
            )
        return updated

    def release(self, review: ChoiceReview) -> None:
        """Save ``review`` and drop the claim."""
        self._conn.execute(
            "UPDATE choice_reviews SET state = ?, body = ?, claim = NULL WHERE id = ?",
            (review.state, review.model_dump_json(), review.id),
        )

    def cancel_for_run(self, run_id: str) -> list[str]:
        """Cancel the run's pending reviews (a cancelled or finished run). Returns ids."""
        cancelled: list[str] = []
        for review in self.pending(run_id=run_id):
            review.state = "cancelled"
            self.release(review)
            cancelled.append(review.id)
        return cancelled


class ChoiceResolvedError(ValueError):
    """The choice review isn't pending any more (TAGS-CHOOSE-5: decided once)."""

    def __init__(self, review_id: str, state: str) -> None:
        super().__init__(f"choice review {review_id} is already {state}")
        self.review_id = review_id
        self.state = state


class ChoiceBusyError(ValueError):
    """A job is applying a decision for this review right now."""

    def __init__(self, review_id: str) -> None:
        super().__init__(f"choice review {review_id} is being decided; try again shortly")
        self.review_id = review_id


class AppMoveConflicts:
    """``MoveConflictStore`` backed by the ``move_conflicts`` table (LIBRARY-MOVE-5a)."""

    def __init__(self, db: AppDB) -> None:
        self.db = db

    @property
    def _conn(self) -> sqlite3.Connection:
        return self.db._conn  # pyright: ignore[reportPrivateUsage]

    def add(self, conflict: MoveConflict) -> None:
        self._conn.execute(
            "INSERT INTO move_conflicts (id, profile, run_id, step_id, album_id, state, body,"
            " created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                conflict.id,
                conflict.profile,
                conflict.run_id,
                conflict.step_id,
                conflict.album_id,
                conflict.state,
                conflict.model_dump_json(),
                conflict.created_at.isoformat(),
            ),
        )

    def get(self, conflict_id: str) -> MoveConflict | None:
        row = self._conn.execute(
            "SELECT body FROM move_conflicts WHERE id = ?", (conflict_id,)
        ).fetchone()
        return MoveConflict.model_validate_json(row["body"]) if row else None

    def pending(self, profile: str | None = None, run_id: str | None = None) -> list[MoveConflict]:
        """Pending conflicts, oldest first."""
        sql, args = "SELECT body FROM move_conflicts WHERE state = 'pending'", list[Any]()
        if profile is not None:
            sql, args = sql + " AND profile = ?", [*args, profile]
        if run_id is not None:
            sql, args = sql + " AND run_id = ?", [*args, run_id]
        rows = self._conn.execute(sql + " ORDER BY created_at, id", args).fetchall()
        return [MoveConflict.model_validate_json(r["body"]) for r in rows]

    def claim(self, conflict_id: str, job: str) -> MoveConflict:
        """Reserve a pending conflict for one decision. Raises ``KeyError`` (unknown),
        ``MoveResolvedError`` (not pending) or ``MoveBusyError`` (claimed)."""
        cur = self._conn.execute(
            "UPDATE move_conflicts SET claim = ? WHERE id = ? AND state = 'pending'"
            " AND claim IS NULL",
            (job, conflict_id),
        )
        conflict = self.get(conflict_id)
        if conflict is None:
            raise KeyError(conflict_id)
        if cur.rowcount != 1:
            if conflict.state != "pending":
                raise MoveResolvedError(conflict_id, conflict.state)
            raise MoveBusyError(conflict_id)
        return conflict

    def set_claim(self, conflict_id: str, job: str | None) -> None:
        self._conn.execute("UPDATE move_conflicts SET claim = ? WHERE id = ?", (job, conflict_id))

    def release(self, conflict: MoveConflict) -> None:
        """Save ``conflict`` and drop the claim."""
        self._conn.execute(
            "UPDATE move_conflicts SET state = ?, body = ?, claim = NULL WHERE id = ?",
            (conflict.state, conflict.model_dump_json(), conflict.id),
        )

    def cancel_for_run(self, run_id: str) -> list[str]:
        """Cancel the run's pending conflicts (a cancelled or finished run). Returns ids."""
        cancelled: list[str] = []
        for conflict in self.pending(run_id=run_id):
            conflict.state = "cancelled"
            self.release(conflict)
            cancelled.append(conflict.id)
        return cancelled


class MoveResolvedError(ValueError):
    """The move conflict isn't pending any more (LIBRARY-MOVE-5a: decided once)."""

    def __init__(self, conflict_id: str, state: str) -> None:
        super().__init__(f"move conflict {conflict_id} is already {state}")
        self.conflict_id = conflict_id
        self.state = state


class MoveBusyError(ValueError):
    """A job is retrying this conflict right now."""

    def __init__(self, conflict_id: str) -> None:
        super().__init__(f"move conflict {conflict_id} is being decided; try again shortly")
        self.conflict_id = conflict_id


class CleanupResolvedError(ValueError):
    """The cleanup decision isn't pending any more (FILES-CLEANUP-14: decided once)."""

    def __init__(self, decision_id: str, state: str) -> None:
        super().__init__(f"cleanup decision {decision_id} is already {state}")
        self.decision_id = decision_id
        self.state = state


class CleanupBusyError(ValueError):
    """A job is cleaning the folder of this decision right now."""

    def __init__(self, decision_id: str) -> None:
        super().__init__(f"cleanup decision {decision_id} is being applied; try again shortly")
        self.decision_id = decision_id


class AppCleanupDecisions:
    """``CleanupDecisionStore`` backed by the ``cleanup_decisions`` table
    (S-FILES-CLEANUP FILES-CLEANUP-14)."""

    def __init__(self, db: AppDB) -> None:
        self.db = db

    @property
    def _conn(self) -> sqlite3.Connection:
        return self.db._conn  # pyright: ignore[reportPrivateUsage]

    def add(self, decision: CleanupDecision) -> None:
        self._conn.execute(
            "INSERT INTO cleanup_decisions (id, profile, run_id, step_id, state, body,"
            " created_at, deadline) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                decision.id,
                decision.profile,
                decision.run_id,
                decision.step_id,
                decision.state,
                decision.model_dump_json(),
                decision.created_at.isoformat(),
                _utc(decision.deadline) if decision.deadline is not None else None,
            ),
        )

    def get(self, decision_id: str) -> CleanupDecision | None:
        row = self._conn.execute(
            "SELECT body FROM cleanup_decisions WHERE id = ?", (decision_id,)
        ).fetchone()
        return CleanupDecision.model_validate_json(row["body"]) if row else None

    def pending(
        self, profile: str | None = None, run_id: str | None = None
    ) -> list[CleanupDecision]:
        """Pending decisions, oldest first."""
        sql, args = "SELECT body FROM cleanup_decisions WHERE state = 'pending'", list[Any]()
        if profile is not None:
            sql, args = sql + " AND profile = ?", [*args, profile]
        if run_id is not None:
            sql, args = sql + " AND run_id = ?", [*args, run_id]
        rows = self._conn.execute(sql + " ORDER BY created_at, id", args).fetchall()
        return [CleanupDecision.model_validate_json(r["body"]) for r in rows]

    def overdue(self, now: datetime) -> list[CleanupDecision]:
        """Pending, unclaimed decisions whose deadline passed."""
        rows = self._conn.execute(
            "SELECT body FROM cleanup_decisions WHERE state = 'pending' AND claim IS NULL"
            " AND deadline IS NOT NULL AND deadline <= ? ORDER BY deadline, id",
            (_utc(now),),
        ).fetchall()
        return [CleanupDecision.model_validate_json(r["body"]) for r in rows]

    def next_deadline(self) -> datetime | None:
        row = self._conn.execute(
            "SELECT MIN(deadline) FROM cleanup_decisions WHERE state = 'pending'"
            " AND deadline IS NOT NULL"
        ).fetchone()
        return datetime.fromisoformat(row[0]) if row and row[0] else None

    def claim(self, decision_id: str, job: str) -> CleanupDecision:
        """Reserve a pending decision for one job. Raises ``KeyError`` (unknown),
        ``CleanupResolvedError`` (not pending) or ``CleanupBusyError`` (claimed)."""
        cur = self._conn.execute(
            "UPDATE cleanup_decisions SET claim = ? WHERE id = ? AND state = 'pending'"
            " AND claim IS NULL",
            (job, decision_id),
        )
        decision = self.get(decision_id)
        if decision is None:
            raise KeyError(decision_id)
        if cur.rowcount != 1:
            if decision.state != "pending":
                raise CleanupResolvedError(decision_id, decision.state)
            raise CleanupBusyError(decision_id)
        return decision

    def set_claim(self, decision_id: str, job: str) -> None:
        self._conn.execute(
            "UPDATE cleanup_decisions SET claim = ? WHERE id = ? AND claim IS NOT NULL",
            (job, decision_id),
        )

    def release(self, decision: CleanupDecision) -> None:
        """Save ``decision`` and drop the claim."""
        self._conn.execute(
            "UPDATE cleanup_decisions SET state = ?, body = ?, claim = NULL WHERE id = ?",
            (decision.state, decision.model_dump_json(), decision.id),
        )

    def cancel_for_run(self, run_id: str) -> list[str]:
        """Cancel the run's pending decisions (a cancelled or finished run). Returns ids."""
        cancelled: list[str] = []
        for decision in self.pending(run_id=run_id):
            decision.state = "cancelled"
            self.release(decision)
            cancelled.append(decision.id)
        return cancelled


class AppJournal:
    """``Journal`` backed by the app DB's ``journal`` table (JOURNAL-8)."""

    def __init__(self, db: AppDB) -> None:
        self.db = db

    @property
    def _conn(self) -> sqlite3.Connection:
        return self.db._conn  # pyright: ignore[reportPrivateUsage]

    def begin(self, entry: JournalEntry) -> None:
        if entry.state != "pending":
            raise JournalError(f"journal entry {entry.id} is {entry.state}, not pending")
        try:
            # Autocommit connection: the row is committed when execute returns (JOURNAL-1).
            self._conn.execute(
                "INSERT INTO journal (id, profile, changeset_id, run_id, state, body,"
                " created_at) VALUES (?, ?, ?, ?, 'pending', ?, ?)",
                (
                    entry.id,
                    entry.profile,
                    entry.changeset_id,
                    entry.run_id,
                    entry.model_dump_json(),
                    entry.created_at.isoformat(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise JournalError(f"journal entry {entry.id} exists") from exc

    def complete(self, entry_id: str, result: ApplyResult) -> JournalEntry:
        return self._store(completed(self._get(entry_id), result, datetime.now(UTC)))

    def fail(self, entry_id: str, error: str) -> JournalEntry:
        return self._store(failed(self._get(entry_id), error, datetime.now(UTC)))

    def pending(self, profile: str) -> list[JournalEntry]:
        rows = self._conn.execute(
            "SELECT body FROM journal WHERE profile = ? AND state = 'pending'"
            " ORDER BY created_at, id",
            (profile,),
        ).fetchall()
        return [JournalEntry.model_validate_json(r["body"]) for r in rows]

    def get(self, entry_id: str) -> JournalEntry | None:
        row = self._conn.execute("SELECT body FROM journal WHERE id = ?", (entry_id,)).fetchone()
        return JournalEntry.model_validate_json(row["body"]) if row else None

    def for_run(self, run_id: str) -> list[JournalEntry]:
        rows = self._conn.execute(
            "SELECT body FROM journal WHERE run_id = ? ORDER BY created_at, id", (run_id,)
        ).fetchall()
        return [JournalEntry.model_validate_json(r["body"]) for r in rows]

    def for_changeset(self, changeset_id: str) -> list[JournalEntry]:
        rows = self._conn.execute(
            "SELECT body FROM journal WHERE changeset_id = ? ORDER BY created_at, id",
            (changeset_id,),
        ).fetchall()
        return [JournalEntry.model_validate_json(r["body"]) for r in rows]

    def mark_undone(self, entry_id: str, by: str) -> None:
        self._store(undone(self._get(entry_id), by))

    def recover(self, entry: JournalEntry) -> None:
        self._store(recovered(self._get(entry.id), entry))

    def progress(self, entry: JournalEntry) -> None:
        self._store(progressed(self._get(entry.id), entry))

    def settle(self, entry: JournalEntry) -> None:
        self._store(recovered(self._get(entry.id), entry))

    def uncertain(self, profile: str) -> list[JournalEntry]:
        rows = self._conn.execute(
            "SELECT body FROM journal WHERE profile = ? AND state = 'applied'"
            " AND json_extract(body, '$.uncertain') = 1 ORDER BY created_at, id",
            (profile,),
        ).fetchall()
        return [JournalEntry.model_validate_json(r["body"]) for r in rows]

    def _get(self, entry_id: str) -> JournalEntry:
        entry = self.get(entry_id)
        if entry is None:
            raise JournalError(f"no journal entry {entry_id}")
        return entry

    def _store(self, entry: JournalEntry) -> JournalEntry:
        self._conn.execute(
            "UPDATE journal SET state = ?, body = ?, completed_at = ?, undone_by = ? WHERE id = ?",
            (
                entry.state,
                entry.model_dump_json(),
                entry.completed_at.isoformat() if entry.completed_at else None,
                entry.undone_by,
                entry.id,
            ),
        )
        return entry


class AppTriggers:
    """Dedup records and webhook secret hashes (F-TRIGGERS TRIGGERS-17, -19 to -22)."""

    def __init__(self, db: AppDB) -> None:
        self.db = db

    @property
    def _conn(self) -> sqlite3.Connection:
        return self.db._conn  # pyright: ignore[reportPrivateUsage]

    # -- dedup -----------------------------------------------------------------------

    def record(self, profile: str, workflow: str, input_path: str) -> DedupRecord | None:
        """The last run for this input of ``workflow``, with that run's current state."""
        row = self._conn.execute(
            "SELECT t.fingerprint, t.run_id, t.undone_at, j.state FROM trigger_inputs t"
            " LEFT JOIN jobs j ON j.run_id = t.run_id AND j.kind = 'run'"
            " WHERE t.profile = ? AND t.workflow = ? AND t.input_path = ?",
            (profile, workflow, input_path),
        ).fetchone()
        if row is None:
            return None
        return DedupRecord(
            row["fingerprint"], row["run_id"], row["state"], row["undone_at"] is not None
        )

    def records(self, profile: str, workflow: str) -> dict[str, DedupRecord]:
        """Every input of ``workflow`` with its last run (the inbox, DASHBOARD-1)."""
        rows = self._conn.execute(
            "SELECT t.input_path, t.fingerprint, t.run_id, t.undone_at, j.state"
            " FROM trigger_inputs t"
            " LEFT JOIN jobs j ON j.run_id = t.run_id AND j.kind = 'run'"
            " WHERE t.profile = ? AND t.workflow = ?",
            (profile, workflow),
        ).fetchall()
        return {
            r["input_path"]: DedupRecord(
                r["fingerprint"], r["run_id"], r["state"], r["undone_at"] is not None
            )
            for r in rows
        }

    def run_input(self, run_id: str) -> tuple[str, str] | None:
        """``(input_path, fingerprint)`` recorded when ``run_id`` started, while it is
        still the input's last run (DASHBOARD-18)."""
        row = self._conn.execute(
            "SELECT input_path, fingerprint FROM trigger_inputs WHERE run_id = ?", (run_id,)
        ).fetchone()
        return (row["input_path"], row["fingerprint"]) if row else None

    def mark_undone(self, run_id: str) -> bool:
        """The run's import was undone (DASHBOARD-9); the record stays."""
        cur = self._conn.execute(
            "UPDATE trigger_inputs SET undone_at = ? WHERE run_id = ?", (_now(), run_id)
        )
        return cur.rowcount > 0

    def remember(
        self, profile: str, workflow: str, input_path: str, fingerprint: str, run_id: str
    ) -> None:
        self._conn.execute(
            "INSERT INTO trigger_inputs (profile, workflow, input_path, fingerprint, run_id,"
            " updated_at) VALUES (?, ?, ?, ?, ?, ?)"
            " ON CONFLICT (profile, workflow, input_path) DO UPDATE SET"
            " fingerprint = excluded.fingerprint, run_id = excluded.run_id,"
            " updated_at = excluded.updated_at, undone_at = NULL",
            (profile, workflow, input_path, fingerprint, run_id, _now()),
        )

    def active_run(self, profile: str, workflow: str, trigger: str) -> str | None:
        """A queued or running run of ``workflow`` started by ``trigger`` (TRIGGERS-14)."""
        row = self._conn.execute(
            "SELECT run_id FROM jobs WHERE kind = 'run' AND profile = ? AND workflow = ?"
            " AND trigger = ? AND state IN ('queued', 'running') ORDER BY created_at LIMIT 1",
            (profile, workflow, trigger),
        ).fetchone()
        return row["run_id"] if row else None

    # -- paused workflows (TRIGGERS-28) ---------------------------------------------

    def is_paused(self, profile: str, workflow: str) -> bool:
        row = self._conn.execute(
            "SELECT 1 FROM paused_workflows WHERE profile = ? AND workflow = ?",
            (profile, workflow),
        ).fetchone()
        return row is not None

    def set_paused(self, profile: str, workflow: str, paused: bool) -> None:
        if paused:
            self._conn.execute(
                "INSERT OR IGNORE INTO paused_workflows (profile, workflow, paused_at)"
                " VALUES (?, ?, ?)",
                (profile, workflow, _now()),
            )
        else:
            self._conn.execute(
                "DELETE FROM paused_workflows WHERE profile = ? AND workflow = ?",
                (profile, workflow),
            )

    def last_fired(self, profile: str, workflow: str, trigger: str) -> Job | None:
        row = self._conn.execute(
            "SELECT * FROM jobs WHERE kind = 'run' AND profile = ? AND workflow = ?"
            " AND trigger = ? ORDER BY created_at DESC, id DESC LIMIT 1",
            (profile, workflow, trigger),
        ).fetchone()
        return _job(row) if row else None

    # -- webhook secrets (hashes only) -----------------------------------------------

    def set_webhook_hash(self, profile: str, name: str, sha256: str) -> None:
        self._conn.execute(
            "INSERT INTO webhook_secrets (profile, name, sha256, created_at) VALUES (?, ?, ?, ?)"
            " ON CONFLICT (profile, name) DO UPDATE SET sha256 = excluded.sha256,"
            " created_at = excluded.created_at",
            (profile, name, sha256, _now()),
        )

    def webhook_hash(self, profile: str, name: str) -> str | None:
        row = self._conn.execute(
            "SELECT sha256 FROM webhook_secrets WHERE profile = ? AND name = ?", (profile, name)
        ).fetchone()
        return row["sha256"] if row else None

    def webhooks(self, profile: str | None = None) -> list[tuple[str, str, datetime]]:
        """``(profile, name, created_at)`` of every webhook that has a secret."""
        rows = self._conn.execute(
            "SELECT profile, name, created_at FROM webhook_secrets"
            " WHERE ? IS NULL OR profile = ? ORDER BY profile, name",
            (profile, profile),
        ).fetchall()
        return [(r["profile"], r["name"], datetime.fromisoformat(r["created_at"])) for r in rows]

    def delete_webhook(self, profile: str, name: str) -> bool:
        cur = self._conn.execute(
            "DELETE FROM webhook_secrets WHERE profile = ? AND name = ?", (profile, name)
        )
        return cur.rowcount > 0


class AppLanes:
    """A run's lanes (C-LANES ``run_lanes``) and resolved ``ctx.hold`` holds (LANES-14).

    Implements the engine's ``LaneStore``.
    """

    def __init__(self, db: AppDB) -> None:
        self.db = db

    @property
    def _conn(self) -> sqlite3.Connection:
        return self.db._conn  # pyright: ignore[reportPrivateUsage]

    def load(self, run_id: str) -> dict[str, Lane]:
        rows = self._conn.execute(
            "SELECT * FROM run_lanes WHERE run_id = ? ORDER BY seq", (run_id,)
        ).fetchall()
        return {row["key"]: _lane(row) for row in rows}

    def save(self, run_id: str, lanes: Iterable[Lane]) -> None:
        now = _now()
        with self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            for lane in lanes:
                self._conn.execute(
                    "INSERT INTO run_lanes (run_id, key, label, state, position, holds, steps,"
                    " passes, seq, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?,"
                    " (SELECT COALESCE(MAX(seq), 0) + 1 FROM run_lanes WHERE run_id = ?), ?)"
                    " ON CONFLICT (run_id, key) DO UPDATE SET label = excluded.label,"
                    " state = excluded.state, position = excluded.position,"
                    " holds = excluded.holds, steps = excluded.steps,"
                    " passes = excluded.passes, updated_at = excluded.updated_at",
                    (
                        run_id,
                        lane.key,
                        lane.label,
                        lane.state,
                        lane.position,
                        json.dumps([h.as_json() for h in lane.holds]),
                        json.dumps(lane.steps),
                        json.dumps(lane.passes),
                        run_id,
                        now,
                    ),
                )

    def drop_hold(self, run_id: str, keys: Iterable[str], ref: str) -> list[str]:
        """Remove the hold ``ref`` from waiting lanes ``keys`` (a gate continued for those
        albums only, DASHBOARD-11). Returns the keys it was removed from."""
        dropped: list[str] = []
        with self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            for key in keys:
                row = self._conn.execute(
                    "SELECT holds FROM run_lanes WHERE run_id = ? AND key = ?"
                    " AND state = 'waiting'",
                    (run_id, key),
                ).fetchone()
                if row is None:
                    continue
                holds = [h for h in json.loads(row["holds"]) if _hold(h).ref != ref]
                self._conn.execute(
                    "UPDATE run_lanes SET holds = ?, updated_at = ? WHERE run_id = ? AND key = ?",
                    (json.dumps(holds), _now(), run_id, key),
                )
                dropped.append(key)
        return dropped

    def rename(self, run_id: str, old: str, new: str, label: str | None = None) -> None:
        """LANES-14: keep position, holds and history; optionally a new label."""
        self._conn.execute(
            "UPDATE run_lanes SET key = ?, label = COALESCE(?, label), updated_at = ?"
            " WHERE run_id = ? AND key = ?",
            (new, label, _now(), run_id, old),
        )

    def set_state(
        self, run_id: str, keys: Iterable[str], state: str, *, only_from: Iterable[str]
    ) -> list[str]:
        """Move lanes ``keys`` that are in one of ``only_from`` to ``state`` (a final state
        clears position and holds). Returns the keys that moved."""
        moved: list[str] = []
        sources = list(only_from)
        marks = ",".join("?" for _ in sources)
        final = state in FINAL_LANE_STATES
        for key in keys:
            cur = self._conn.execute(
                "UPDATE run_lanes SET state = ?, updated_at = ?"
                + (", position = NULL, holds = '[]'" if final else "")
                + f" WHERE run_id = ? AND key = ? AND state IN ({marks})",
                (state, _now(), run_id, key, *sources),
            )
            if cur.rowcount == 1:
                moved.append(key)
        return moved

    def live(
        self, profile: str | None, workflow: str | None
    ) -> tuple[list[tuple[str, Lane, datetime]], list[Job]]:
        """UI-REFRESH-24: lanes in no final state of runs that are queued, running or
        waiting (with when each last changed), oldest run first; and those runs that have
        no lanes yet."""
        sql = (
            "SELECT * FROM jobs WHERE kind = 'run'"
            " AND state IN ('queued', 'running', 'waiting_review')"
        )
        args: list[Any] = []
        if profile is not None:
            sql, args = sql + " AND profile = ?", [*args, profile]
        if workflow is not None:
            sql, args = sql + " AND workflow = ?", [*args, workflow]
        jobs = [_job(r) for r in self._conn.execute(sql + " ORDER BY created_at, id", args)]
        finals = sorted(FINAL_LANE_STATES)
        marks = ",".join("?" for _ in finals)
        lanes: list[tuple[str, Lane, datetime]] = []
        starting: list[Job] = []
        for job in jobs:
            has = self._conn.execute(
                "SELECT 1 FROM run_lanes WHERE run_id = ? LIMIT 1", (job.run,)
            ).fetchone()
            if has is None:
                if job.state != "waiting_review":
                    starting.append(job)
                continue
            rows = self._conn.execute(
                f"SELECT * FROM run_lanes WHERE run_id = ? AND state NOT IN ({marks}) ORDER BY seq",
                (job.run, *finals),
            ).fetchall()
            lanes += [
                (job.run, _lane(row), datetime.fromisoformat(row["updated_at"])) for row in rows
            ]
        return lanes, starting

    def failed(
        self, profile: str | None, workflow: str | None, limit: int = 50
    ) -> list[tuple[str, Lane, datetime]]:
        """UI-REFRESH-27: failed lanes of finished runs (with when each failed), newest
        first. A run is left out once a later run of the same input exists."""
        sql = (
            "SELECT l.* FROM run_lanes l JOIN jobs j ON j.run_id = l.run_id"
            " WHERE j.kind = 'run' AND l.state = 'failed'"
            " AND j.state NOT IN ('queued', 'running', 'waiting_review')"
            " AND (j.input IS NULL OR NOT EXISTS (SELECT 1 FROM jobs n WHERE n.kind = 'run'"
            " AND n.profile = j.profile AND n.workflow IS j.workflow AND n.input = j.input"
            " AND (n.created_at > j.created_at OR (n.created_at = j.created_at AND n.id > j.id))))"
        )
        args: list[Any] = []
        if profile is not None:
            sql, args = sql + " AND j.profile = ?", [*args, profile]
        if workflow is not None:
            sql, args = sql + " AND j.workflow = ?", [*args, workflow]
        rows = self._conn.execute(
            sql + " ORDER BY l.updated_at DESC, l.seq DESC LIMIT ?", [*args, limit]
        ).fetchall()
        return [
            (row["run_id"], _lane(row), datetime.fromisoformat(row["updated_at"])) for row in rows
        ]

    def counts(self, run_ids: Iterable[str]) -> dict[str, dict[str, int]]:
        """Run id -> lane state -> count (LANES-9), in one query."""
        ids = list(run_ids)
        if not ids:
            return {}
        marks = ",".join("?" for _ in ids)
        rows = self._conn.execute(
            f"SELECT run_id, state, COUNT(*) AS n FROM run_lanes WHERE run_id IN ({marks})"
            " GROUP BY run_id, state",
            ids,
        ).fetchall()
        out: dict[str, dict[str, int]] = {}
        for row in rows:
            out.setdefault(row["run_id"], {})[row["state"]] = int(row["n"])
        return out

    def resolve_hold(self, run_id: str, ref: str) -> None:
        self._conn.execute(
            "INSERT OR IGNORE INTO resolved_holds (run_id, ref) VALUES (?, ?)", (run_id, ref)
        )

    def resolved_holds(self, run_id: str) -> list[str]:
        rows = self._conn.execute(
            "SELECT ref FROM resolved_holds WHERE run_id = ?", (run_id,)
        ).fetchall()
        return [row["ref"] for row in rows]

    def busy(self, run_id: str) -> dict[str, str]:
        """Albums with an ``active`` or ``waiting`` lane in another unfinished run of the
        same profile (F-IN-PLACE IN-PLACE-4)."""
        rows = self._conn.execute(
            "SELECT l.key, l.run_id FROM run_lanes AS l JOIN jobs AS j ON j.run_id = l.run_id"
            " WHERE l.run_id != ? AND l.state IN ('active', 'waiting')"
            " AND j.state IN ('queued', 'running', 'waiting_review')"
            " AND j.profile = (SELECT profile FROM jobs WHERE run_id = ?)",
            (run_id, run_id),
        ).fetchall()
        return {row["key"]: row["run_id"] for row in rows}

    def open_albums(self, run_id: str) -> set[str]:
        """Albums with an ``active`` or ``waiting`` lane in any unfinished run of the same
        profile, this one included (F-ARTIST-VARIANTS ARTIST-VARIANTS-12d)."""
        rows = self._conn.execute(
            "SELECT l.key FROM run_lanes AS l JOIN jobs AS j ON j.run_id = l.run_id"
            " WHERE l.state IN ('active', 'waiting')"
            " AND j.state IN ('queued', 'running', 'waiting_review')"
            " AND j.profile = (SELECT profile FROM jobs WHERE run_id = ?)",
            (run_id,),
        ).fetchall()
        return {row["key"] for row in rows}

    def seen(self, run_id: str) -> set[str]:
        """Albums with a lane, not cancelled, in another run of the same workflow and
        profile (F-IN-PLACE IN-PLACE-6a)."""
        rows = self._conn.execute(
            "SELECT DISTINCT l.key FROM run_lanes AS l JOIN jobs AS j ON j.run_id = l.run_id"
            " JOIN jobs AS me ON me.run_id = ?"
            " WHERE l.run_id != ? AND l.state != 'cancelled'"
            " AND j.profile = me.profile AND j.workflow IS me.workflow",
            (run_id, run_id),
        ).fetchall()
        return {row["key"] for row in rows}


def _hold(value: Any) -> Hold:
    return Hold(value["kind"], str(value["ref"]))


def _lane(row: sqlite3.Row) -> Lane:
    return Lane(
        key=row["key"],
        label=row["label"],
        state=row["state"],
        position=row["position"],
        holds=[_hold(h) for h in json.loads(row["holds"])],
        steps={str(k): str(v) for k, v in json.loads(row["steps"]).items()},
        passes={str(k): int(v) for k, v in json.loads(row["passes"]).items()},
    )


NotificationState = Literal["pending", "sent", "failed"]


class StoredNotification(BaseModel):
    """A rule notification to one target (S-NOTIFY NOTIFY-9, -15)."""

    id: str
    profile: str
    run_id: str | None
    event: str
    dedup_key: str
    target: str
    state: NotificationState
    attempts: int = 0
    message: Notification
    items: list[QueueRef] = []
    remind_after: int | None = None
    """Seconds between reminders (``review.needed`` only); None: no reminders."""
    remind_limit: int = 0
    reminders: int = 0
    reminding: bool = False
    parent: str | None = None
    created_at: datetime
    sent_at: datetime | None = None
    last_reminded_at: datetime | None = None
    error: str | None = None


class AppNotifications:
    """The ``notifications`` table: rule notifications recorded before they are sent."""

    def __init__(self, db: AppDB) -> None:
        self.db = db

    @property
    def _conn(self) -> sqlite3.Connection:
        return self.db._conn  # pyright: ignore[reportPrivateUsage]

    def add(
        self,
        *,
        profile: str,
        run_id: str | None,
        event: str,
        dedup_key: str,
        target: str,
        message: Notification,
        items: Iterable[QueueRef] = (),
        remind_after: int | None = None,
        remind_limit: int = 0,
        parent: str | None = None,
        now: datetime | None = None,
    ) -> StoredNotification | None:
        """Record a notification as ``pending``; ``None`` if this transition was already
        recorded for this target (NOTIFY-9)."""
        row = self._conn.execute(
            "INSERT OR IGNORE INTO notifications (id, profile, run_id, event, dedup_key, target,"
            " state, message, items, remind_after, remind_limit, reminding, parent, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, 'pending', ?, ?, ?, ?, ?, ?, ?) RETURNING *",
            (
                new_ulid(),
                profile,
                run_id,
                event,
                dedup_key,
                target,
                message.model_dump_json(),
                json.dumps([i.model_dump(mode="json") for i in items]),
                remind_after,
                remind_limit,
                int(remind_after is not None),
                parent,
                _utc(now) if now is not None else _now(),
            ),
        ).fetchone()
        return _notification(row) if row else None

    def get(self, notification_id: str) -> StoredNotification | None:
        row = self._conn.execute(
            "SELECT * FROM notifications WHERE id = ?", (notification_id,)
        ).fetchone()
        return _notification(row) if row else None

    def attempt(self, notification_id: str, attempts: int) -> None:
        self._conn.execute(
            "UPDATE notifications SET attempts = ? WHERE id = ?", (attempts, notification_id)
        )

    def finish(
        self, notification_id: str, ok: bool, error: str | None, now: datetime | None = None
    ) -> None:
        when = _utc(now) if now is not None else _now()
        self._conn.execute(
            "UPDATE notifications SET state = ?, error = ?, sent_at = ?,"
            " reminding = CASE WHEN ? THEN reminding ELSE 0 END,"
            " last_reminded_at = ? WHERE id = ?",
            ("sent" if ok else "failed", error, when, int(ok), when, notification_id),
        )

    def pending(self) -> list[StoredNotification]:
        rows = self._conn.execute(
            "SELECT * FROM notifications WHERE state = 'pending' ORDER BY created_at, id"
        ).fetchall()
        return [_notification(r) for r in rows]

    def reminding(self) -> list[StoredNotification]:
        """Sent ``review.needed`` notifications that may still need reminders (NOTIFY-15)."""
        rows = self._conn.execute(
            "SELECT * FROM notifications WHERE reminding = 1 AND state = 'sent'"
            " ORDER BY created_at, id"
        ).fetchall()
        return [_notification(r) for r in rows]

    def reminded(self, notification_id: str, now: datetime) -> None:
        self._conn.execute(
            "UPDATE notifications SET reminders = reminders + 1, last_reminded_at = ?,"
            " reminding = CASE WHEN reminders + 1 >= remind_limit THEN 0 ELSE 1 END"
            " WHERE id = ?",
            (_utc(now), notification_id),
        )

    def stop_reminding(self, notification_id: str) -> None:
        self._conn.execute(
            "UPDATE notifications SET reminding = 0 WHERE id = ?", (notification_id,)
        )

    def for_run(self, run_id: str) -> list[StoredNotification]:
        rows = self._conn.execute(
            "SELECT * FROM notifications WHERE run_id = ? ORDER BY created_at, id", (run_id,)
        ).fetchall()
        return [_notification(r) for r in rows]

    def for_profile(self, profile: str) -> list[StoredNotification]:
        rows = self._conn.execute(
            "SELECT * FROM notifications WHERE profile = ? ORDER BY created_at, id", (profile,)
        ).fetchall()
        return [_notification(r) for r in rows]


def _notification(row: sqlite3.Row) -> StoredNotification:
    data = dict(row)
    data["message"] = json.loads(data["message"])
    data["items"] = json.loads(data["items"])
    data["reminding"] = bool(data["reminding"])
    return StoredNotification.model_validate(data)


class SqliteEventSink:
    """``EventSink`` backed by the app DB (RUN-7: persisted before fan-out)."""

    def __init__(self, db: AppDB) -> None:
        self.db = db

    def append(self, event: Event) -> None:
        self.db.append_event(event)

    def append_many(self, events: Sequence[Event]) -> list[str | None]:
        return self.db.append_events(events)

    def since(self, run_id: str, seq: int) -> list[Event]:
        return self.db.events_since(run_id, seq)


def _job(row: sqlite3.Row) -> Job:
    data = dict(row)
    data["payload"] = json.loads(data["payload"])
    data["result"] = json.loads(data["result"]) if data.get("result") else None
    return Job.model_validate(data)


class AlbumRemoval(BaseModel):
    """Write-ahead record of one album removed by an import undo (DASHBOARD-8)."""

    id: str
    profile: str
    run_id: str
    album_id: str
    label: str
    delete_files: bool
    state: Literal["pending", "removed", "failed"]
    deleted: list[str] = []
    error: str | None = None
    created_at: datetime
    completed_at: datetime | None = None
    snapshot: AlbumSnapshot | None = None
    """The album as it was before (LIBRARY-PRUNE-4); ``None`` for import undo records."""


class AppRemovals:
    """``album_removals``: written before an album is removed, completed after."""

    def __init__(self, db: AppDB) -> None:
        self.db = db

    @property
    def _conn(self) -> sqlite3.Connection:
        return self.db._conn  # pyright: ignore[reportPrivateUsage]

    def begin(
        self,
        profile: str,
        run_id: str,
        album_id: str,
        label: str,
        delete_files: bool,
        snapshot: AlbumSnapshot | None = None,
    ) -> AlbumRemoval:
        removal = AlbumRemoval(
            id=new_ulid(),
            profile=profile,
            run_id=run_id,
            album_id=album_id,
            label=label,
            delete_files=delete_files,
            state="pending",
            created_at=datetime.now(UTC),
            snapshot=snapshot,
        )
        self._conn.execute(
            "INSERT INTO album_removals (id, profile, run_id, album_id, label, delete_files,"
            " state, created_at, snapshot) VALUES (?, ?, ?, ?, ?, ?, 'pending', ?, ?)",
            (
                removal.id,
                profile,
                run_id,
                album_id,
                label,
                int(delete_files),
                removal.created_at.isoformat(),
                snapshot.model_dump_json() if snapshot is not None else None,
            ),
        )
        return removal

    def finish(
        self,
        removal_id: str,
        state: Literal["removed", "failed"],
        *,
        deleted: list[str] | None = None,
        error: str | None = None,
    ) -> None:
        self._conn.execute(
            "UPDATE album_removals SET state = ?, deleted = ?, error = ?, completed_at = ?"
            " WHERE id = ?",
            (state, json.dumps(deleted or []), error, _now(), removal_id),
        )

    def pending(self, profile: str) -> list[AlbumRemoval]:
        rows = self._conn.execute(
            "SELECT * FROM album_removals WHERE profile = ? AND state = 'pending'"
            " ORDER BY created_at, id",
            (profile,),
        ).fetchall()
        return [_removal(r) for r in rows]

    def for_run(self, run_id: str) -> list[AlbumRemoval]:
        rows = self._conn.execute(
            "SELECT * FROM album_removals WHERE run_id = ? ORDER BY created_at, id", (run_id,)
        ).fetchall()
        return [_removal(r) for r in rows]


def _removal(row: sqlite3.Row) -> AlbumRemoval:
    data = dict(row)
    data["delete_files"] = bool(data["delete_files"])
    data["deleted"] = json.loads(data["deleted"])
    raw = data.pop("snapshot", None)
    data["snapshot"] = AlbumSnapshot.model_validate_json(raw) if raw else None
    return AlbumRemoval.model_validate(data)


class AppRemovalJournal:
    """``RemovalJournal`` over ``album_removals`` for one profile (LIBRARY-PRUNE-4)."""

    def __init__(self, db: AppDB, profile: str) -> None:
        self.removals = AppRemovals(db)
        self.profile = profile

    def begin(self, run_id: str, album: AlbumSnapshot, label: str, *, delete_files: bool) -> str:
        return self.removals.begin(
            self.profile, run_id, album.id, label, delete_files, snapshot=album
        ).id

    def finish(
        self,
        record_id: str,
        state: Literal["removed", "failed"],
        *,
        deleted: list[str] | None = None,
        error: str | None = None,
    ) -> None:
        self.removals.finish(record_id, state, deleted=deleted, error=error)


class PruneResolvedError(ValueError):
    """The prune decision isn't pending any more (decided once)."""

    def __init__(self, decision_id: str, state: str) -> None:
        super().__init__(f"prune decision {decision_id} is already {state}")
        self.decision_id = decision_id
        self.state = state


class PruneBusyError(ValueError):
    """A job is applying this prune decision right now."""

    def __init__(self, decision_id: str) -> None:
        super().__init__(f"prune decision {decision_id} is being applied; try again shortly")
        self.decision_id = decision_id


class AppPruneDecisions:
    """``PruneDecisionStore`` backed by ``prune_decisions`` (S-LIBRARY-PRUNE)."""

    def __init__(self, db: AppDB) -> None:
        self.db = db

    @property
    def _conn(self) -> sqlite3.Connection:
        return self.db._conn  # pyright: ignore[reportPrivateUsage]

    def add(self, decision: PruneDecision) -> None:
        self._conn.execute(
            "INSERT INTO prune_decisions (id, profile, run_id, step_id, state, body,"
            " created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                decision.id,
                decision.profile,
                decision.run_id,
                decision.step_id,
                decision.state,
                decision.model_dump_json(),
                decision.created_at.isoformat(),
            ),
        )

    def get(self, decision_id: str) -> PruneDecision | None:
        row = self._conn.execute(
            "SELECT body FROM prune_decisions WHERE id = ?", (decision_id,)
        ).fetchone()
        return PruneDecision.model_validate_json(row["body"]) if row else None

    def pending(self, profile: str | None = None, run_id: str | None = None) -> list[PruneDecision]:
        """Pending decisions, oldest first."""
        sql, args = "SELECT body FROM prune_decisions WHERE state = 'pending'", list[Any]()
        if profile is not None:
            sql, args = sql + " AND profile = ?", [*args, profile]
        if run_id is not None:
            sql, args = sql + " AND run_id = ?", [*args, run_id]
        rows = self._conn.execute(sql + " ORDER BY created_at, id", args).fetchall()
        return [PruneDecision.model_validate_json(r["body"]) for r in rows]

    def claim(self, decision_id: str, job: str) -> PruneDecision:
        """Reserve a pending decision for one job. Raises ``KeyError`` (unknown),
        ``PruneResolvedError`` (not pending) or ``PruneBusyError`` (claimed)."""
        cur = self._conn.execute(
            "UPDATE prune_decisions SET claim = ? WHERE id = ? AND state = 'pending'"
            " AND claim IS NULL",
            (job, decision_id),
        )
        decision = self.get(decision_id)
        if decision is None:
            raise KeyError(decision_id)
        if cur.rowcount != 1:
            if decision.state != "pending":
                raise PruneResolvedError(decision_id, decision.state)
            raise PruneBusyError(decision_id)
        return decision

    def set_claim(self, decision_id: str, job: str) -> None:
        self._conn.execute(
            "UPDATE prune_decisions SET claim = ? WHERE id = ? AND claim IS NOT NULL",
            (job, decision_id),
        )

    def release(self, decision: PruneDecision) -> None:
        """Save ``decision`` and drop the claim."""
        self._conn.execute(
            "UPDATE prune_decisions SET state = ?, body = ?, claim = NULL WHERE id = ?",
            (decision.state, decision.model_dump_json(), decision.id),
        )

    def cancel_for_run(self, run_id: str) -> list[str]:
        """Cancel the run's pending decisions (a cancelled or finished run). Returns ids."""
        cancelled: list[str] = []
        for decision in self.pending(run_id=run_id):
            decision.state = "cancelled"
            self.release(decision)
            cancelled.append(decision.id)
        return cancelled


@dataclass(frozen=True)
class StoredWorkflowReview:
    """One row of ``workflow_ai_reviews`` (F-AI-SAFETY-REVIEW). ``review`` is the task's
    validated answer as JSON."""

    profile: str
    sha256: str
    workflow: str
    provider: str
    model: str
    review: dict[str, Any]
    rejections: list[str]
    created_at: str
    inputs_sha256: str = ""
    """Fingerprint of everything the review was sent (AI-SAFETY-REVIEW-14)."""


class AppWorkflowReviews:
    """The latest AI review of each workflow content hash, per profile. Unlike the AI
    cache it never expires or prunes (AI-SAFETY-REVIEW-6, -9); trust never reads it."""

    def __init__(self, db: AppDB) -> None:
        self.db = db

    @property
    def _conn(self) -> sqlite3.Connection:
        return self.db._conn  # pyright: ignore[reportPrivateUsage]

    def put(self, r: StoredWorkflowReview) -> None:
        self._conn.execute(
            "INSERT OR REPLACE INTO workflow_ai_reviews (profile, sha256, workflow, provider,"
            " model, review, rejections, created_at, inputs_sha256)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                r.profile,
                r.sha256,
                r.workflow,
                r.provider,
                r.model,
                json.dumps(r.review, ensure_ascii=False),
                json.dumps(r.rejections, ensure_ascii=False),
                r.created_at,
                r.inputs_sha256,
            ),
        )

    def get(self, profile: str, sha256: str) -> StoredWorkflowReview | None:
        row = self._conn.execute(
            "SELECT * FROM workflow_ai_reviews WHERE profile = ? AND sha256 = ?",
            (profile, sha256),
        ).fetchone()
        if row is None:
            return None
        return StoredWorkflowReview(
            profile=row["profile"],
            sha256=row["sha256"],
            workflow=row["workflow"],
            provider=row["provider"],
            model=row["model"],
            review=json.loads(row["review"]),
            rejections=json.loads(row["rejections"]),
            created_at=row["created_at"],
            inputs_sha256=row["inputs_sha256"],
        )


DecisionKind = Literal["changeset", "choice", "gate", "cover", "move", "import"]


class DecisionLogEntry(BaseModel):
    """One review decision as it was queued (F-UNDO-STEP UNDO-STEP-6)."""

    id: str
    profile: str
    kind: DecisionKind
    run_id: str
    album_ids: list[str]
    step_id: str
    label: str
    by: str | None = None
    at: datetime
    reopened_at: datetime | None = None


class AppDecisions:
    """The decisions log (UNDO-STEP-6): written when a decision job is queued, read by
    the header's undo menu."""

    def __init__(self, db: AppDB) -> None:
        self.db = db

    @property
    def _conn(self) -> sqlite3.Connection:
        return self.db._conn  # pyright: ignore[reportPrivateUsage]

    def add(
        self,
        *,
        profile: str,
        kind: DecisionKind,
        run_id: str,
        album_ids: Sequence[str],
        step_id: str,
        label: str,
        by: str | None,
    ) -> str:
        entry_id = new_ulid()
        self._conn.execute(
            "INSERT INTO decisions (id, profile, kind, run_id, album_ids, step_id, label,"
            " decided_by, at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                entry_id,
                profile,
                kind,
                run_id,
                json.dumps(list(album_ids)),
                step_id,
                label,
                by,
                _now(),
            ),
        )
        return entry_id

    def get(self, entry_id: str) -> DecisionLogEntry | None:
        row = self._conn.execute("SELECT * FROM decisions WHERE id = ?", (entry_id,)).fetchone()
        return self._entry(row) if row else None

    def latest(self, profile: str, limit: int) -> list[DecisionLogEntry]:
        rows = self._conn.execute(
            "SELECT * FROM decisions WHERE profile = ? ORDER BY at DESC, id DESC LIMIT ?",
            (profile, limit),
        ).fetchall()
        return [self._entry(r) for r in rows]

    def mark_reopened(self, entry_id: str) -> None:
        self._conn.execute("UPDATE decisions SET reopened_at = ? WHERE id = ?", (_now(), entry_id))

    def _entry(self, row: sqlite3.Row) -> DecisionLogEntry:
        return DecisionLogEntry(
            id=row["id"],
            profile=row["profile"],
            kind=row["kind"],
            run_id=row["run_id"],
            album_ids=json.loads(row["album_ids"]),
            step_id=row["step_id"],
            label=row["label"],
            by=row["decided_by"],
            at=row["at"],
            reopened_at=row["reopened_at"],
        )
