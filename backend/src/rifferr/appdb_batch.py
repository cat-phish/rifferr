"""Parked lanes' batches in the app DB (F-BATCH-STEPS BATCH-STEPS-6, -7): the
``batch_parks`` table, joined with ``run_lanes`` so only lanes that still wait at their
batch step count."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable
from datetime import datetime
from typing import Any

from pydantic import JsonValue

from rifferr.appdb import AppDB
from rifferr.engine.batch import Parked

#: Rows whose lane still waits at the step with a batch hold.
_LIVE = (
    "FROM batch_parks p JOIN run_lanes l ON l.run_id = p.run_id AND l.key = p.key"
    " WHERE l.state = 'waiting' AND l.position = p.step_id"
    " AND EXISTS (SELECT 1 FROM json_each(l.holds) h"
    "  WHERE json_extract(h.value, '$.kind') = 'batch')"
)


class AppParks:
    """Implements the engine's ``ParkStore``, and finds the lanes of a batch."""

    def __init__(self, db: AppDB) -> None:
        self.db = db

    @property
    def _conn(self) -> sqlite3.Connection:
        return self.db._conn  # pyright: ignore[reportPrivateUsage]

    def park(self, parked: Iterable[Parked]) -> None:
        rows = [
            (
                p.run_id,
                p.key,
                p.profile,
                p.workflow,
                p.step_id,
                p.params_hash,
                json.dumps(p.params),
                p.query,
                p.parked_at.isoformat(),
            )
            for p in parked
        ]
        with self._conn:
            self._conn.executemany(
                "INSERT OR REPLACE INTO batch_parks (run_id, key, profile, workflow, step_id,"
                " params_hash, params, query, parked_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                rows,
            )

    def parked(
        self, profile: str, workflow: str, step_id: str, params_hash: str | None = None
    ) -> list[Parked]:
        """Lanes parked at the step, oldest first (BATCH-STEPS-7); with ``params_hash``,
        only that batch's (-6)."""
        sql = f"SELECT p.* {_LIVE} AND p.profile = ? AND p.workflow = ? AND p.step_id = ?"
        args: list[Any] = [profile, workflow, step_id]
        if params_hash is not None:
            sql += " AND p.params_hash = ?"
            args.append(params_hash)
        rows = self._conn.execute(sql + " ORDER BY p.parked_at, p.rowid", args).fetchall()
        return [_parked(row) for row in rows]

    def batches(self, profile: str) -> list[tuple[str, str, str]]:
        """(workflow, step id, params hash) of every batch with parked lanes, oldest
        first."""
        rows = self._conn.execute(
            f"SELECT p.workflow, p.step_id, p.params_hash, MIN(p.parked_at) AS first {_LIVE}"
            " AND p.profile = ? GROUP BY p.workflow, p.step_id, p.params_hash ORDER BY first",
            (profile,),
        ).fetchall()
        return [(row["workflow"], row["step_id"], row["params_hash"]) for row in rows]

    def cover(self, job_id: str, lanes: list[JsonValue]) -> None:
        """Add ``run/key`` lanes to a ``batch`` job's ``run_now`` list (BATCH-STEPS-10)."""
        with self._conn:
            row = self._conn.execute("SELECT payload FROM jobs WHERE id = ?", (job_id,)).fetchone()
            payload = json.loads(row["payload"]) if row is not None else {}
            payload["run_now"] = list(dict.fromkeys([*payload.get("run_now", []), *lanes]))
            self._conn.execute(
                "UPDATE jobs SET payload = ? WHERE id = ?", (json.dumps(payload), job_id)
            )

    def run_now(self, job_id: str) -> set[str]:
        """The ``run/key`` lanes Run now covered for this ``batch`` job, read fresh: Run
        now may add some while a chunk runs (BATCH-STEPS-10)."""
        row = self._conn.execute(
            "SELECT json_extract(payload, '$.run_now') AS lanes FROM jobs WHERE id = ?",
            (job_id,),
        ).fetchone()
        return {str(x) for x in json.loads(row["lanes"] or "[]")} if row is not None else set()


def _parked(row: sqlite3.Row) -> Parked:
    return Parked(
        run_id=row["run_id"],
        key=row["key"],
        profile=row["profile"],
        workflow=row["workflow"],
        step_id=row["step_id"],
        params=json.loads(row["params"]),
        query=row["query"],
        parked_at=datetime.fromisoformat(row["parked_at"]),
    )
