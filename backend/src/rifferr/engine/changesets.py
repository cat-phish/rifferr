"""Proposing, storing and applying ChangeSets (C-CHANGESET).

Pure apart from injected interfaces: the backend, the journal, the ChangeSet
store, a clock and an id factory. Only the engine applies ChangeSets, always
through ``apply_changeset``, which journals the intent first (CHANGESET-13,
JOURNAL-1).
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol, cast

from pydantic import BaseModel, ConfigDict, Field, JsonValue

from rifferr.backends.base import ChangeSetRejected, LibraryBackend
from rifferr.core.artist_variants import PendingVariantRename
from rifferr.core.changeset import (
    ChangeProblem,
    ChangeSet,
    ChangeSetAI,
    ChangeSetProposal,
    ChangeSetState,
    ChangeSource,
    FieldChange,
    FileEffect,
    JournalEntry,
    JournalState,
    PlannedEditionRename,
    ProposedTargetChange,
    ShowFields,
    Stamp,
    TargetChange,
    TargetRef,
    same_value,
)
from rifferr.core.facts import PREFIX as FACT_PREFIX
from rifferr.core.moves import MovePlan
from rifferr.core.selection import Selection
from rifferr.core.snapshot import AlbumSnapshot, FieldValue, ItemSnapshot, label
from rifferr.engine.art import apply_planned, changed_art, interrupted_art, plan_art
from rifferr.engine.journal import Journal

#: (event type, data) -> None. Events go on the run's stream (CHANGESET-5).
EmitChange = Callable[[str, dict[str, JsonValue]], None]

log = logging.getLogger(__name__)


class ProposalError(ValueError):
    """A proposal the engine can't turn into ChangeSets (fails the step)."""


@dataclass(frozen=True)
class StoredChangeSet:
    changeset: ChangeSet
    state: ChangeSetState
    resolved_by: str | None = None
    decisions: dict[int, bool] = field(default_factory=dict[int, bool])
    """Field-change index -> accepted, once review decided (CHANGESET-9)."""


class ChangeSetStore(Protocol):
    """Persisted ChangeSets with their state (CHANGESET-5). The app DB in the worker."""

    def add(self, changeset: ChangeSet) -> None:
        """Store a new ChangeSet in state ``proposed``."""
        ...

    def get(self, changeset_id: str) -> StoredChangeSet | None: ...

    def set_state(
        self,
        changeset_id: str,
        state: ChangeSetState,
        *,
        resolved_by: str | None = None,
        decisions: dict[int, bool] | None = None,
    ) -> None: ...

    def for_run(self, run_id: str, state: ChangeSetState | None = None) -> list[StoredChangeSet]:
        """ChangeSets of ``run_id`` (optionally in ``state``), oldest first."""
        ...


class InMemoryChangeSetStore:
    def __init__(self) -> None:
        self.items: dict[str, StoredChangeSet] = {}

    def add(self, changeset: ChangeSet) -> None:
        if changeset.id in self.items:
            raise ValueError(f"ChangeSet {changeset.id} exists")
        self.items[changeset.id] = StoredChangeSet(changeset, "proposed")

    def get(self, changeset_id: str) -> StoredChangeSet | None:
        return self.items.get(changeset_id)

    def set_state(
        self,
        changeset_id: str,
        state: ChangeSetState,
        *,
        resolved_by: str | None = None,
        decisions: dict[int, bool] | None = None,
    ) -> None:
        old = self.items[changeset_id]
        self.items[changeset_id] = StoredChangeSet(
            old.changeset,
            state,
            resolved_by if resolved_by is not None else old.resolved_by,
            dict(decisions) if decisions is not None else old.decisions,
        )

    def for_run(self, run_id: str, state: ChangeSetState | None = None) -> list[StoredChangeSet]:
        return [
            s
            for s in self.items.values()
            if s.changeset.run_id == run_id and (state is None or s.state == state)
        ]


# -- proposing (CHANGESET-3, -4, -14) ---------------------------------------------


class SnapshotIndex:
    """Fields of every album and item a step was given, and item -> album membership.

    ``ctx.albums()`` feeds it; ``propose`` fills ``old`` and drops no-ops from it.
    """

    def __init__(self) -> None:
        self._fields: dict[TargetRef, dict[str, FieldValue]] = {}
        self._album_of: dict[str, str] = {}
        self._albums: dict[str, AlbumSnapshot] = {}

    def add(self, albums: Iterable[AlbumSnapshot]) -> None:
        for album in albums:
            self._albums[album.id] = album
            self._fields[TargetRef(scope="album", id=album.id)] = dict(album.fields)
            for item in album.items:
                self._fields[TargetRef(scope="item", id=item.id)] = dict(item.fields)
                self._album_of[item.id] = album.id

    def fields(self, ref: TargetRef) -> dict[str, FieldValue] | None:
        return self._fields.get(ref)

    def album(self, album_id: str) -> AlbumSnapshot | None:
        """The latest snapshot of an album the step was given."""
        return self._albums.get(album_id)

    def album_of(self, ref: TargetRef) -> str:
        return ref.id if ref.scope == "album" else self._album_of[ref.id]

    def album_for(self, target_id: str) -> str | None:
        """The album an album or item id belongs to, if the step was given it."""
        if target_id in self._albums:
            return target_id
        return self._album_of.get(target_id)


def build_changesets(
    proposal: ChangeSetProposal,
    *,
    current: TargetRef | None,
    snapshots: SnapshotIndex,
    make: Callable[[list[TargetChange], str | None], ChangeSet],
) -> list[ChangeSet]:
    """Resolve the short form, fill ``old``, drop no-ops and split per album.

    ``make(targets, rationale)`` adds the ids and provenance. Returns ``[]`` when
    every field change was a no-op.
    """
    if proposal.changes is not None:
        if current is None:
            raise ProposalError("the short form 'changes' needs a current album or item")
        targets = [ProposedTargetChange(target=current, changes=proposal.changes)]
    else:
        assert proposal.targets is not None
        targets = proposal.targets
    groups: dict[str, list[TargetChange]] = {}
    for t in targets:
        fields = snapshots.fields(t.target)
        if fields is None:
            raise ProposalError(f"{t.target.label()} is not one of this step's targets")
        kept: list[FieldChange] = []
        for c in t.changes:
            now = fields.get(c.field)
            if c.op == "delete" and c.field not in fields:
                continue  # deleting an absent field (CHANGESET-4)
            if c.op == "set" and not c.art_source and c.field in fields and same_value(now, c.new):
                continue  # already the current value (CHANGESET-4)
            old = c.old if c.has_old() else now
            kept.append(FieldChange.model_validate({**c.model_dump(), "old": old}))
        if kept:
            album = snapshots.album_of(t.target)
            groups.setdefault(album, []).append(TargetChange(target=t.target, changes=kept))
    return [make(changes, proposal.rationale) for changes in groups.values()]


def new_changeset(
    targets: list[TargetChange],
    rationale: str | None,
    *,
    id: str,
    profile: str,
    run_id: str | None,
    step_id: str | None,
    source: ChangeSource,
    created_at: datetime,
    ai_input: ChangeSetAI | None = None,
) -> ChangeSet:
    return ChangeSet(
        ai_input=ai_input,
        id=id,
        profile=profile,
        run_id=run_id,
        step_id=step_id,
        source=source,
        rationale=rationale,
        created_at=created_at,
        targets=targets,
    )


def proposed_event(changeset: ChangeSet) -> dict[str, JsonValue]:
    return {
        "changeset_id": changeset.id,
        "targets": [t.target.label() for t in changeset.targets],
        "field_changes": len(changeset.field_changes()),
        "files": len(changeset.files),
    }


# -- applying (CHANGESET-6, -8, -9, JOURNAL-1, -2) ---------------------------------


@dataclass(frozen=True)
class ApplyOutcome:
    state: ChangeSetState
    entry: JournalEntry | None
    problems: list[ChangeProblem] = field(default_factory=list[ChangeProblem])
    error: str | None = None
    """A file apply stopped at a file (LIBRARY-MOVE-10); the album's lane fails."""


def apply_changeset(
    changeset: ChangeSet,
    *,
    backend: LibraryBackend,
    journal: Journal,
    store: ChangeSetStore,
    new_id: Callable[[], str],
    now: Callable[[], datetime],
    emit: EmitChange,
    accepted: list[int] | None = None,
    resolved_by: str | None = None,
    undo_of: str | None = None,
    checked: bool = False,
) -> ApplyOutcome:
    """Apply ``changeset`` (or the ``accepted`` field changes of it) through the journal.

    The journal entry is committed before ``backend.apply`` runs. Ends in
    ``applied``, ``partially_applied`` or ``conflicted``; refused changes
    (``check`` problems) end ``rejected`` without touching the journal.
    ``checked``: the caller ran ``backend.check`` on it just now, so it isn't run again
    here (``backend.apply`` still checks; a refusal there also ends ``rejected``).
    """
    if changeset.files or changeset.library_renames():  # LIBRARY-MOVE-20a: rename-only too
        return _apply_files(
            changeset,
            backend=backend,
            journal=journal,
            store=store,
            new_id=new_id,
            now=now,
            emit=emit,
            resolved_by=resolved_by,
            undo_of=undo_of,
            checked=checked,
        )
    total = len(changeset.field_changes())
    partial = accepted is not None and sorted(set(accepted)) != list(range(total))
    target = changeset.subset(accepted) if accepted is not None else changeset
    decisions = {i: i in set(accepted) for i in range(total)} if accepted is not None else None
    problems = [] if checked else backend.check(target)
    if problems:
        store.set_state(changeset.id, "rejected", resolved_by=resolved_by, decisions=decisions)
        emit(
            "changeset.rejected",
            {
                "changeset_id": changeset.id,
                "problems": [f"{p.target.label()} {p.field}: {p.message}" for p in problems],
            },
        )
        return ApplyOutcome("rejected", None, problems)
    entry = JournalEntry(
        id=new_id(),
        profile=changeset.profile,
        changeset_id=changeset.id,
        run_id=changeset.run_id,
        accepted=sorted(set(accepted)) if partial and accepted is not None else None,
        intended=target.targets,
        art_plans=plan_art(backend, target, journal, undo_of),
        undo_of=undo_of,
        created_at=now(),
    )
    journal.begin(entry)  # durable before anything changes (JOURNAL-1)
    try:
        result = apply_planned(backend, target, entry)
    except ChangeSetRejected as exc:  # check() raced with another writer
        journal.fail(entry.id, str(exc))
        store.set_state(changeset.id, "rejected", resolved_by=resolved_by, decisions=decisions)
        emit("changeset.rejected", {"changeset_id": changeset.id, "problems": [str(exc)]})
        return ApplyOutcome("rejected", journal.get(entry.id), exc.problems)
    except Exception as exc:
        message = f"{type(exc).__name__}: {exc}"
        if changed_art(backend, entry, after=False):
            journal.settle(interrupted_art(entry, message, now()))
        else:
            journal.fail(entry.id, message)
        raise
    entry = journal.complete(entry.id, result)
    if not result.applied:
        store.set_state(changeset.id, "conflicted", resolved_by=resolved_by, decisions=decisions)
        emit(
            "changeset.conflicted",
            {
                "changeset_id": changeset.id,
                "journal_id": entry.id,
                "conflicts": cast(
                    list[JsonValue],
                    [
                        {
                            "target": c.target.label(),
                            "field": c.field,
                            "expected": c.expected,
                            "current": c.current,
                        }
                        for c in result.conflicts
                    ],
                ),
            },
        )
        return ApplyOutcome("conflicted", entry)
    state: ChangeSetState = "partially_applied" if partial else "applied"
    store.set_state(changeset.id, state, resolved_by=resolved_by, decisions=decisions)
    emit(
        "changeset.applied",
        {
            "changeset_id": changeset.id,
            "journal_id": entry.id,
            "partial": partial,
            "effects": len(result.effects),
            "write_failures": [
                {"target": f.target.label(), "path": f.path, "error": f.error}
                for f in result.write_failures
            ],
        },
    )
    return ApplyOutcome(state, entry)


def _apply_files(
    changeset: ChangeSet,
    *,
    backend: LibraryBackend,
    journal: Journal,
    store: ChangeSetStore,
    new_id: Callable[[], str],
    now: Callable[[], datetime],
    emit: EmitChange,
    resolved_by: str | None,
    undo_of: str | None,
    checked: bool,
) -> ApplyOutcome:
    """A FileChangeSet, file by file through the journal (LIBRARY-MOVE-7..10, -6b).

    Accepted or rejected as a whole (LIBRARY-MOVE-16). The journal lists every file as
    ``planned`` before the first one is touched, and records each file's state after it.
    Tag changes (``stamp``) are applied only once every file is ``done``.
    """
    problems = backend.check(changeset) if changeset.targets and not checked else []
    if problems:
        store.set_state(changeset.id, "rejected", resolved_by=resolved_by)
        emit(
            "changeset.rejected",
            {
                "changeset_id": changeset.id,
                "problems": [f"{p.target.label()} {p.field}: {p.message}" for p in problems],
            },
        )
        return ApplyOutcome("rejected", None, problems)
    entry = JournalEntry(
        id=new_id(),
        profile=changeset.profile,
        changeset_id=changeset.id,
        run_id=changeset.run_id,
        intended=changeset.targets,
        art_plans=plan_art(backend, changeset, journal, undo_of),
        files=changeset.files,
        undo_of=undo_of,
        created_at=now(),
    )
    journal.begin(entry)  # every file planned, durable before any is touched (LIBRARY-MOVE-7)
    files = list(entry.files)
    error = _move_files(files, backend, lambda i, f: _record(journal, entry, files, i, f))
    file_failed = error is not None
    result = None
    if error is None and changeset.targets:
        try:
            result = apply_planned(backend, _dated(changeset, now()), entry)
        except Exception as exc:
            error = f"{type(exc).__name__}: {exc}"
    moved = any(f.state in ("copied", "done") for f in files)
    final: JournalState
    if error is None and (result is None or result.applied):
        final = "applied"
    else:
        final = "partial" if moved or (result is not None and result.applied) else "failed"
    if result is not None and not result.applied and error is None:
        error = "tag changes conflicted after the files moved"
    removed = _remove_emptied(changeset, files, backend) if final == "applied" else []
    settled = entry.model_copy(
        update={
            "state": final,
            "files": files,
            "effects": result.effects if result is not None and result.applied else [],
            "write_failures": result.write_failures if result is not None else [],
            "conflicts": result.conflicts if result is not None else [],
            "error": error,
            "completed_at": now(),
        }
    )
    if error and not file_failed and changed_art(backend, entry, after=False):
        settled = interrupted_art(settled, error, now())
    journal.settle(settled)
    states: dict[JournalState, ChangeSetState] = {
        "applied": "applied",
        "partial": "partially_applied",
        "failed": "conflicted",
    }
    state = states[final]
    if final == "failed" and file_failed:
        # LIBRARY-MOVE-10: no field conflicted; the lane fails and a retry plans the move anew,
        # so it must not wait in review as conflicted (B-121: "Propose again" would drop it).
        state = "rejected"
        resolved_by = f"move failed: {error}"
    store.set_state(changeset.id, state, resolved_by=resolved_by)
    emit(
        "changeset.applied" if state in ("applied", "partially_applied") else f"changeset.{state}",
        {
            "changeset_id": changeset.id,
            "journal_id": settled.id,
            "partial": final == "partial",
            "files": cast(
                list[JsonValue],
                [{"src": f.src, "dst": f.dst, "state": f.state} for f in files],
            ),
            "error": error,
            "removed_folders": cast(list[JsonValue], removed),
        },
    )
    return ApplyOutcome(state, journal.get(settled.id), error=error)


def _remove_emptied(
    changeset: ChangeSet, files: Sequence[FileEffect], backend: LibraryBackend
) -> list[str]:
    """LIBRARY-MOVE-11: once every file moved, the source folders the move emptied go,
    up to the library folders and the step's ``directory`` (never those themselves).
    Copies leave their sources, so they empty nothing. Never fails the apply."""
    sources = [f.src for f in files if f.mode == "move" and f.state == "done"]
    if not sources:
        return []
    roots = [str(d) for d in backend.library_dirs()] if backend.capabilities.files else []
    directory = (changeset.replan or {}).get("directory")
    if isinstance(directory, str):
        roots.append(directory)
    try:
        return backend.remove_emptied_folders(sources, roots)
    except Exception:  # a folder left behind is never worth failing a finished move
        log.warning("removing emptied folders failed", exc_info=True)
        return []


def _dated(changeset: ChangeSet, at: datetime) -> ChangeSet:
    """The tag part of a FileChangeSet, ``stamp.field`` set to the apply date (-6b)."""
    stamp = changeset.stamp
    targets = changeset.targets
    if stamp is not None:
        today = at.astimezone().strftime(stamp.format)
        targets = [
            t.model_copy(
                update={
                    "changes": [
                        c.model_copy(update={"new": today})
                        if c.field == stamp.field and c.op == "set"
                        else c
                        for c in t.changes
                    ]
                }
            )
            for t in targets
        ]
    return changeset.model_copy(update={"files": [], "stamp": None, "targets": targets})


def _record(
    journal: Journal, entry: JournalEntry, files: list[FileEffect], i: int, effect: FileEffect
) -> None:
    files[i] = effect
    journal.progress(entry.model_copy(update={"files": list(files)}))


def _move_files(
    files: list[FileEffect], backend: LibraryBackend, record: Callable[[int, FileEffect], None]
) -> str | None:
    """planned -> copied -> done for an album's files (LIBRARY-MOVE-8, -9), in three passes
    so the library paths change in one transaction: copy and verify each file, point the
    library at the verified copies, then remove the sources. A failure stops at that file
    (-10); the files before it still finish. Returns the error."""
    error: str | None = None
    touched: list[int] = []
    for i, effect in enumerate(files):
        if effect.state in ("done", "skipped"):
            continue
        try:
            if effect.state == "planned":
                files[i] = backend.copy_file(effect)  # verified destination, or an atomic rename
                record(i, files[i])
            elif backend.file_sha256(effect.dst) != effect.sha256:  # undo of a copy
                raise ValueError(f"{effect.dst} is missing or changed; {effect.src} is kept")
        except Exception as exc:
            error = f"{effect.src}: {exc}"
            break
        touched.append(i)
    tracked = [files[i] for i in touched if files[i].tracked]
    pathed = touched
    try:
        if tracked:
            backend.set_paths(tracked)
    except Exception:  # find the file it failed on: the ones before it keep their new paths
        pathed: list[int] = []
        for i in touched:
            try:
                if files[i].tracked:
                    backend.set_paths([files[i]])
            except Exception as exc:
                error = error or f"{files[i].src}: {exc}"
                break
            pathed.append(i)
    for i in pathed:
        effect = files[i]
        if effect.state != "copied":
            continue
        try:
            files[i] = backend.remove_source(effect) if effect.mode == "move" else _done(effect)
        except Exception as exc:
            error = error or f"{effect.src}: {exc}"
            break
        record(i, files[i])
    return error


def _done(effect: FileEffect) -> FileEffect:
    return effect.model_copy(update={"state": "done"})


def reject_changeset(
    changeset_id: str, *, store: ChangeSetStore, emit: EmitChange, resolved_by: str | None = None
) -> None:
    store.set_state(changeset_id, "rejected", resolved_by=resolved_by)
    emit("changeset.rejected", {"changeset_id": changeset_id})


# -- current values and re-proposing (REVIEW-QUEUE-3, -5, CHANGESET-8) ---------------


class CurrentTarget(BaseModel):
    """What one target of a ChangeSet holds now (REVIEW-QUEUE-3)."""

    model_config = ConfigDict(extra="forbid")

    target: TargetRef
    label: str
    missing: bool = False
    fields: dict[str, FieldValue] = Field(
        default_factory=dict[str, FieldValue],
        description="Only the fields the ChangeSet changes; an absent field is left out",
    )


def current_values(backend: LibraryBackend, changeset: ChangeSet) -> list[CurrentTarget]:
    """The current values of the fields ``changeset`` changes, per target, read from the
    backend's snapshots. Writes nothing."""
    out: list[CurrentTarget] = []
    found: dict[TargetRef, AlbumSnapshot | None] = {}
    for scope in ("album", "item"):
        ids = tuple(t.target.id for t in changeset.targets if t.target.scope == scope)
        if not ids:
            continue
        for album in backend.query(Selection(scope=scope, ids=ids)):
            if scope == "album":
                found[TargetRef(scope="album", id=album.id)] = album
            for item in album.items if scope == "item" else []:
                found[TargetRef(scope="item", id=item.id)] = album
    for t in changeset.targets:
        album = found.get(t.target)
        if album is None:
            out.append(CurrentTarget(target=t.target, label=t.target.label(), missing=True))
            continue
        snap = (
            album
            if t.target.scope == "album"
            else next(i for i in album.items if i.id == t.target.id)
        )
        wanted = {c.field for c in t.changes}
        out.append(
            CurrentTarget(
                target=t.target,
                label=label(snap),
                fields={k: v for k, v in snap.fields.items() if k in wanted},
            )
        )
    return out


def changeset_album(backend: LibraryBackend, changeset: ChangeSet) -> AlbumSnapshot | None:
    """The album ``changeset`` is about, as it is now; None when it left the library
    (REVIEW-CONTEXT-8)."""
    ref = changeset.album or (changeset.targets[0].target if changeset.targets else None)
    if ref is None:
        return None
    found = backend.query(Selection(scope=ref.scope, ids=(ref.id,)))
    return found[0] if found else None


def shown_values(
    backend: LibraryBackend, changeset: ChangeSet, album: AlbumSnapshot
) -> dict[str, FieldValue]:
    """The album's current values of ``changeset.show.album``, facts included; a field
    the album lacks is None (REVIEW-CONTEXT-6)."""
    names = changeset.show.album if changeset.show is not None else []
    asked = [n for n in names if n.startswith(FACT_PREFIX)]
    facts = backend.album_facts(album, only=asked) if asked else {}
    fields = {**album.fields, **facts}
    return {n: fields.get(n) for n in names}


class TrackRow(BaseModel):
    """One track of a ChangeSet's album (REVIEW-CONTEXT-7)."""

    model_config = ConfigDict(extra="forbid")

    id: str
    disc: int | None = None
    track: int | None = None
    title: str | None = None
    length: float | None = None
    fields: dict[str, FieldValue] = Field(default_factory=dict[str, FieldValue])


class TrackList(BaseModel):
    """The album's current tracks; ``missing`` when it left the library (REVIEW-CONTEXT-7, -8)."""

    model_config = ConfigDict(extra="forbid")

    items: list[TrackRow] = Field(default_factory=list[TrackRow])
    total_length: float = 0.0
    truncated: bool = False
    missing: bool = False


#: At most this many tracks per answer (REVIEW-CONTEXT-7).
MAX_TRACKS = 500


def track_list(backend: LibraryBackend, changeset: ChangeSet) -> TrackList:
    """The tracks of ``changeset``'s album in disc and track order, with ``show.item``
    fields. Writes nothing."""
    album = changeset_album(backend, changeset)
    if album is None:
        return TrackList(missing=True)
    extra = changeset.show.item if changeset.show is not None else []

    def num(value: FieldValue) -> float | None:
        return (
            float(value) if isinstance(value, int | float) and not isinstance(value, bool) else None
        )

    def order(i: ItemSnapshot) -> tuple[float, float]:
        return (num(i.fields.get("disc")) or 0, num(i.fields.get("track")) or 0)

    rows: list[TrackRow] = []
    total = 0.0
    for item in sorted(album.items, key=order):
        f = item.fields
        length = num(f.get("length"))
        total += length or 0
        disc, track = num(f.get("disc")), num(f.get("track"))
        title = f.get("title")
        rows.append(
            TrackRow(
                id=item.id,
                disc=int(disc) if disc is not None else None,
                track=int(track) if track is not None else None,
                title=title if isinstance(title, str) else None,
                length=length,
                fields={n: f.get(n) for n in extra},
            )
        )
    return TrackList(items=rows[:MAX_TRACKS], total_length=total, truncated=len(rows) > MAX_TRACKS)


def repropose_targets(
    changeset: ChangeSet, current: list[CurrentTarget], accepted: list[int] | None = None
) -> list[TargetChange]:
    """The field changes of ``changeset`` again, each ``old`` taken from ``current``
    (CHANGESET-8). Only the ``accepted`` ones if review accepted a subset; no-ops on
    the current values (CHANGESET-4) and targets that no longer exist are dropped."""
    now = {c.target: c for c in current}
    wanted = None if accepted is None else set(accepted)
    out: list[TargetChange] = []
    index = 0
    for t in changeset.targets:
        kept: list[FieldChange] = []
        cur = now.get(t.target)
        for c in t.changes:
            i, index = index, index + 1
            if wanted is not None and i not in wanted:
                continue
            if cur is None or cur.missing:
                continue
            present = c.field in cur.fields
            value = cur.fields.get(c.field)
            if c.op == "delete" and not present:
                continue
            if c.op == "set" and present and same_value(value, c.new):
                continue
            kept.append(c.model_copy(update={"old": value}))
        if kept:
            out.append(TargetChange(target=t.target, changes=kept))
    return out


def file_changeset(
    plan: MovePlan,
    stamp: Stamp | None,
    old_stamp: FieldValue | None,
    *,
    id: str,
    profile: str,
    run_id: str,
    step_id: str,
    source: str,
    now: datetime,
    show: ShowFields | None = None,
    changes: Sequence[FieldChange] = (),
    rationale: str | None = None,
    variant_renames: Sequence[PendingVariantRename] = (),
    edition_renames: Sequence[PlannedEditionRename] = (),
) -> ChangeSet:
    """One album's FileChangeSet (S-LIBRARY-MOVE), with the ``stamp`` change set to
    ``now``'s local date (LIBRARY-MOVE-6b). ``old_stamp`` is the field's current value.
    ``changes`` are more field changes to the album, applied after the files (COVERS-RESIZE-1)."""
    album_changes = [c for c in changes if c.old != c.new or c.op == "delete"]
    if not plan.files:  # rename-only (LIBRARY-MOVE-20a): nothing moved, so nothing to stamp
        stamp = None
    if stamp is not None:
        today = now.astimezone().strftime(stamp.format)
        album_changes.append(FieldChange(field=stamp.field, old=old_stamp, new=today))
    targets: list[TargetChange] = []
    if album_changes:
        targets.append(TargetChange(target=plan.album, changes=album_changes))
    return ChangeSet(
        id=id,
        profile=profile,
        run_id=run_id,
        step_id=step_id,
        source=ChangeSource(kind="step", name=source),
        rationale=rationale or f"{source}: {plan.src_dir} -> {plan.dst_dir}",
        created_at=now,
        targets=targets,
        files=plan.files,
        stamp=stamp,
        album=plan.album,
        show=show,
        variant_renames=list(variant_renames),
        edition_renames=list(edition_renames),
    )
