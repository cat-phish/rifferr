"""Cover file planning is optional for backends that hold art in memory."""

from __future__ import annotations

from datetime import datetime
from typing import Protocol, runtime_checkable

from rifferr.backends.base import LibraryBackend
from rifferr.core.changeset import ApplyResult, ArtPlan, ChangeSet, JournalEntry
from rifferr.core.covers import ART_FIELD
from rifferr.engine.journal import Journal


@runtime_checkable
class ArtFileBackend(LibraryBackend, Protocol):
    def plan_art(self, changes: ChangeSet) -> list[ArtPlan]: ...
    def art_conflicts(self, plans: list[ArtPlan]) -> list[str]: ...
    def apply(
        self, changes: ChangeSet, *, art_plans: list[ArtPlan] | None = None
    ) -> ApplyResult: ...


def plan_art(
    backend: LibraryBackend, changes: ChangeSet, journal: Journal, undo_of: str | None
) -> list[ArtPlan]:
    if not any(c.field == ART_FIELD for t in changes.targets for c in t.changes):
        return []
    original = journal.get(undo_of) if undo_of else None
    if original and original.art_plans:
        return [p.inverse() for p in reversed(original.art_plans)]
    return backend.plan_art(changes) if isinstance(backend, ArtFileBackend) else []


def changed_art(backend: LibraryBackend, entry: JournalEntry, *, after: bool) -> list[str]:
    if not entry.art_plans:
        return []
    if not isinstance(backend, ArtFileBackend):
        return ["backend cannot verify journaled cover files"]
    plans = [p.inverse() for p in entry.art_plans] if after else entry.art_plans
    return backend.art_conflicts(plans)


def interrupted_art(entry: JournalEntry, error: str, now: datetime) -> JournalEntry:
    """A file moved but the whole plan did not finish. Keep both names for review."""
    return entry.model_copy(
        update={"state": "applied", "uncertain": True, "error": error, "completed_at": now}
    )


def apply_planned(backend: LibraryBackend, changes: ChangeSet, entry: JournalEntry) -> ApplyResult:
    if not entry.art_plans:
        return backend.apply(changes)
    assert isinstance(backend, ArtFileBackend)
    return backend.apply(changes, art_plans=entry.art_plans)
