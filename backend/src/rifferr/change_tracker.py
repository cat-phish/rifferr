"""Request-scoped profile change tracking for the batch idle clock (BATCH-STEPS-8)."""

from __future__ import annotations

import contextlib
import contextvars
from collections.abc import Iterator

_touched_profiles: contextvars.ContextVar[set[str] | None] = contextvars.ContextVar(
    "rifferr_touched_profiles", default=None
)


def note_profile_change(profile: str) -> None:
    """Record that the current HTTP request mutated ``profile``."""
    touched = _touched_profiles.get()
    if touched is not None:
        touched.add(profile)


@contextlib.contextmanager
def track_profile_changes() -> Iterator[set[str]]:
    """Collect the profiles mutated during one HTTP request."""
    touched: set[str] = set()
    token = _touched_profiles.set(touched)
    try:
        yield touched
    finally:
        _touched_profiles.reset(token)
