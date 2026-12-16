"""App DB schema migrations (API-1), applied when the app DB opens. Moved out of
``appdb.py``, which re-exports ``migrate``, ``migrations`` and ``schema_version``."""

from __future__ import annotations

import importlib.resources
import re
import sqlite3
from datetime import UTC, datetime

from rifferr.migrations import legacy_lanes


def _now() -> str:
    return datetime.now(UTC).isoformat()


_MIGRATION_FILE = re.compile(r"^(\d{3})_([a-z0-9_]+)\.sql$")
#: Work a migration needs beyond SQL, run after it in the same transaction.
_PYTHON_MIGRATIONS = {28: legacy_lanes.backfill}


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
            f"{sql}\n"
        )
        try:
            conn.executescript(script)
            if then := _PYTHON_MIGRATIONS.get(version):
                then(conn)
            conn.commit()
        except sqlite3.IntegrityError:
            conn.rollback()  # applied by another process meanwhile
        except BaseException:
            conn.rollback()
            raise
    return schema_version(conn)
