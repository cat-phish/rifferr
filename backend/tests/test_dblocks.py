"""B-079: a lock timeout logs which processes have the database open."""

from __future__ import annotations

import logging
import os
import sqlite3
import sys
from pathlib import Path

import pytest

from rifferr.appdb import AppDB
from rifferr.dblocks import holders


@pytest.mark.skipif(sys.platform != "linux", reason="reads /proc")
def test_holders_lists_this_process(tmp_path: Path) -> None:
    db = tmp_path / "x.db"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE t (x)")
    try:
        assert any(h.startswith(f"{os.getpid()} ") for h in holders(db))
    finally:
        conn.close()
    assert holders(tmp_path / "none.db") == []


@pytest.mark.skipif(sys.platform != "linux", reason="reads /proc")
def test_app_db_lock_timeout_logs_who_holds_it(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    db = AppDB(tmp_path / "rifferr.db")
    db._conn.execute("PRAGMA busy_timeout = 0")  # pyright: ignore[reportPrivateUsage]
    other = sqlite3.connect(tmp_path / "rifferr.db", isolation_level=None)
    other.execute("BEGIN EXCLUSIVE")
    try:
        with caplog.at_level(logging.ERROR), pytest.raises(sqlite3.OperationalError):
            db._conn.execute("BEGIN IMMEDIATE")  # pyright: ignore[reportPrivateUsage]
    finally:
        other.rollback()
        other.close()
        db.close()
    assert f"open in: {os.getpid()} " in caplog.text
