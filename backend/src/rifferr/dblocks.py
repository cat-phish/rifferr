"""Who has a SQLite database open, logged when a call fails with ``database is locked``
(B-079): the traceback says which call failed, this says which process held the lock."""

from __future__ import annotations

import logging
import os
import sqlite3
from pathlib import Path

log = logging.getLogger(__name__)


def is_locked(exc: BaseException) -> bool:
    return isinstance(exc, sqlite3.OperationalError) and "locked" in str(exc)


def holders(db: Path) -> list[str]:
    """``pid command`` for every process with ``db`` (or its journal or WAL) open.
    Linux only (``/proc``); processes of other users aren't visible."""
    names = {str(db), f"{db}-journal", f"{db}-wal"}
    found: list[str] = []
    try:
        pids = [p for p in os.listdir("/proc") if p.isdigit()]
    except OSError:
        return found
    for pid in pids:
        try:
            fds = os.listdir(f"/proc/{pid}/fd")
            if not any(os.readlink(f"/proc/{pid}/fd/{fd}") in names for fd in fds):
                continue
            with open(f"/proc/{pid}/cmdline", "rb") as f:
                cmd = f.read().replace(b"\0", b" ").decode(errors="replace").strip()
        except OSError:
            continue
        found.append(f"{pid} {cmd[:200]}")
    return found


def log_lock(db: Path, exc: BaseException) -> None:
    """Log the processes holding ``db`` when ``exc`` is a lock timeout."""
    if not is_locked(exc):
        return
    try:
        open_by = holders(db.resolve())
    except Exception:  # diagnostics must never hide the real error
        log.exception("couldn't list the processes holding %s", db)
        return
    log.error(
        "%s: %s (this process %d); open in: %s",
        db,
        exc,
        os.getpid(),
        "; ".join(open_by) or "no process found (or not Linux)",
    )
