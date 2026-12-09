"""Migration 028: backfill ``run_lanes`` for runs suspended before C-LANES.

Those runs kept their holds in the job payload (``holds``: ChangeSet ids, ``gates``:
review gate ids) and resumed after the step ``resume_after``. Every backfilled lane
gets all of the run's holds, so the run still resumes only once all are decided.

Lanes are keyed by album id. An item-only ChangeSet doesn't say which album it is
for, so its lane is keyed by the ChangeSet id; on resume the engine ends that lane
``gone`` and finds the run's real albums at the same step (LANES-1, -12).
"""

from __future__ import annotations

import json
import logging
import sqlite3
from datetime import UTC, datetime
from typing import Any

from rifferr.core.changeset import ChangeSet
from rifferr.core.review import ReviewGate
from rifferr.core.workflow import load_workflow

log = logging.getLogger(__name__)


def backfill(conn: sqlite3.Connection) -> None:
    """Runs inside the caller's transaction. Skips runs that already have lanes."""
    runs = conn.execute(
        "SELECT run_id, payload FROM jobs AS j WHERE kind = 'run' AND state = 'waiting_review'"
        " AND NOT EXISTS (SELECT 1 FROM run_lanes AS l WHERE l.run_id = j.run_id)"
    ).fetchall()
    now = datetime.now(UTC).isoformat()
    for run_id, raw in runs:
        try:
            position, holds, albums = _read(conn, json.loads(raw))
        except Exception:  # one unreadable run must not stop the server from starting
            log.warning("run %s: no lanes backfilled, it stays waiting", run_id, exc_info=True)
            continue
        if not albums:
            log.warning("run %s: nothing holds it, no lanes backfilled", run_id)
            continue
        for seq, (key, label) in enumerate(albums.items(), start=1):
            conn.execute(
                "INSERT INTO run_lanes (run_id, key, label, state, position, holds, seq,"
                " updated_at) VALUES (?, ?, ?, 'waiting', ?, ?, ?, ?)",
                (run_id, key, label, position, holds, seq, now),
            )
        log.info("run %s: backfilled %d lane(s)", run_id, len(albums))


def _read(
    conn: sqlite3.Connection, payload: dict[str, Any]
) -> tuple[str | None, str, dict[str, str]]:
    """``(next step id, holds JSON, lane key -> label)`` of one suspended run."""
    ids = [s.id for s in load_workflow(payload["source"])[0].steps]
    after = ids.index(payload["resume_after"])
    position = ids[after + 1] if after + 1 < len(ids) else None
    changesets = [str(c) for c in payload.get("holds") or []]
    gates = [str(g) for g in payload.get("gates") or []]
    albums: dict[str, str] = {}
    for gate_id in gates:
        row = conn.execute("SELECT body FROM review_gates WHERE id = ?", (gate_id,)).fetchone()
        if row is not None:
            for album in ReviewGate.model_validate_json(row[0]).albums:
                albums[album.target.id] = album.label
    for changeset_id in changesets:
        row = conn.execute("SELECT body FROM changesets WHERE id = ?", (changeset_id,)).fetchone()
        if row is None:
            continue
        cs = ChangeSet.model_validate_json(row[0])
        album_ref = next((t.target for t in cs.targets if t.target.scope == "album"), cs.album)
        if album_ref is not None:
            albums.setdefault(album_ref.id, f"album {album_ref.id}")
        else:
            albums[changeset_id] = cs.first_target().label()
    holds = [{"kind": "changeset", "ref": c} for c in changesets]
    holds += [{"kind": "gate", "ref": g} for g in gates]
    return position, json.dumps(holds), albums
