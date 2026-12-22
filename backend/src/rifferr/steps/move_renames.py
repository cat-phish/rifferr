"""Rename and retry from a move conflict (F-EDITION-RENAMES EDITION-RENAMES-9 .. -12).

What the conflict card can rename, the recheck when the decision arrives, and the
journaled title change that runs before the original move is tried again. The run
album gets a title-only ChangeSet. The album in the way gets its title change and
folder move in one FileChangeSet, planned with the conflict step's stored settings.
Everything here only reads; ``rename_first`` applies through the ``apply`` callback,
which goes through the engine and its journal.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping, Set
from datetime import UTC, datetime
from pathlib import Path

from pydantic import ValidationError

from rifferr.backends.base import CapabilityError, LibraryBackend, QueryError, TemplateError
from rifferr.core.changeset import (
    ChangeSet,
    ChangeSource,
    FieldChange,
    TargetChange,
    TargetRef,
)
from rifferr.core.ids import new_ulid
from rifferr.core.moves import (
    MoveBlocker,
    MoveConflict,
    MovePlan,
    MoveRename,
    MoveRenameOffer,
    MoveSettings,
)
from rifferr.core.selection import Selection
from rifferr.core.snapshot import AlbumSnapshot, FieldValue, label
from rifferr.engine.changesets import file_changeset, new_changeset
from rifferr.steps.variant_offers import under

#: The one field these actions change (the spec's Non-goals: no other field).
TITLE = "album"

#: Applies a ChangeSet through the engine (journal first); returns an error or None.
Apply = Callable[[ChangeSet], str | None]


def plan(
    backend: LibraryBackend,
    album_id: str,
    settings: MoveSettings,
    overrides: Mapping[str, FieldValue] | None = None,
) -> MovePlan | None:
    """The album's move plan with a ``library.move`` step's stored settings."""
    plans = backend.plan_moves(
        Selection(ids=(album_id,), scope="album"),
        mode=settings.mode,
        formats=settings.formats,
        directory=Path(settings.directory) if settings.directory else None,
        artifacts=settings.artifacts,
        art_in_subfolders=settings.art_in_subfolders,
        overrides=overrides,
    )
    return plans[0] if plans else None


def _album(backend: LibraryBackend, album_id: str) -> AlbumSnapshot | None:
    found = backend.query(Selection(ids=(album_id,), scope="album"))
    return found[0] if found else None


def _title(album: AlbumSnapshot) -> str:
    value = album.fields.get(TITLE)
    return value if isinstance(value, str) else ""


def _blocker(
    backend: LibraryBackend, plan: MovePlan, settings: MoveSettings, open_albums: Set[str]
) -> tuple[MoveBlocker | None, str | None]:
    """The library album in the destination folder, or why it can't be renamed here."""
    if not plan.dst_dir or plan.dst_dir == plan.src_dir:
        return None, "no other album is in the destination folder"
    ids = [i for i in backend.albums_in(plan.dst_dir) if i != plan.album.id]
    if not ids:
        return None, f"no library album is in {plan.dst_dir}"
    if len(ids) > 1:
        return None, f"{len(ids)} library albums are in {plan.dst_dir}"
    album = _album(backend, ids[0])
    if album is None:
        return None, f"no library album is in {plan.dst_dir}"
    name = label(album)
    roots = [settings.directory] if settings.directory else [str(d) for d in backend.library_dirs()]
    if any(not any(under(i.path, r) for r in roots) for i in album.items):
        return None, f"{name} has files outside {', '.join(roots)}"
    if album.id in open_albums:
        return None, f"{name} is in an unfinished run"
    return MoveBlocker(album_id=album.id, label=name, album=_title(album)), None


def rename_offer(
    backend: LibraryBackend, plan: MovePlan, settings: MoveSettings, open_albums: Set[str]
) -> MoveRenameOffer | None:
    """The card's rename actions for a conflicted ``plan`` (EDITION-RENAMES-9).
    ``open_albums`` are albums with an unfinished lane, the conflicted one left out."""
    album = _album(backend, plan.album.id)
    if album is None:
        return None
    blocker, reason = _blocker(backend, plan, settings, open_albums)
    return MoveRenameOffer(album=_title(album), blocker=blocker, blocker_reason=reason)


def _recheck(
    backend: LibraryBackend, conflict: MoveConflict, rename: MoveRename, open_albums: Set[str]
) -> tuple[MovePlan | None, str | None]:
    """The run album's current plan, or why the rename can't go ahead now: the album is no
    longer offered, or its title changed since the card was made (EDITION-RENAMES-10)."""
    stored = conflict.rename_title(rename)
    if stored is None:
        return None, f"this card can't rename album {rename.album_id}"
    current_plan = plan(backend, conflict.album_id, conflict.settings)
    if current_plan is None:
        return None, f"{conflict.album_id} is no longer in the library"
    fresh = rename_offer(backend, current_plan, conflict.settings, open_albums)
    if fresh is None:
        return None, f"{conflict.album_id} is no longer in the library"
    if rename.album_id == conflict.album_id:
        current = fresh.album
    elif fresh.blocker is not None and fresh.blocker.album_id == rename.album_id:
        current = fresh.blocker.album
    else:
        return None, fresh.blocker_reason or "that album is no longer in the way"
    if current != stored:
        return None, f"the title changed to {current!r} since the card was shown"
    return current_plan, None


def _preview(
    backend: LibraryBackend, conflict: MoveConflict, album: AlbumSnapshot, title: str, dst: str
) -> str | None:
    """Why the album in the way can't move under ``title`` with the conflict step's
    settings, or None (EDITION-RENAMES-11: checked before anything changes)."""
    moved = plan(backend, album.id, conflict.settings, {TITLE: title})
    if moved is None:
        return f"{label(album)} is no longer in the library"
    problems = [f"{moved.label}: {c}" for c in moved.conflicts]
    if os.path.realpath(moved.dst_dir) == os.path.realpath(dst):
        problems.append(f"{moved.label}: the new title keeps it in {dst}")
    return "; ".join(problems) or None


def _title_changeset(
    conflict: MoveConflict, album: AlbumSnapshot, title: str, *, id: str, now: datetime
) -> ChangeSet:
    change = FieldChange(field=TITLE, op="set", old=album.fields.get(TITLE), new=title)
    return new_changeset(
        [TargetChange(target=TargetRef(scope="album", id=album.id), changes=[change])],
        f"Rename {label(album)} to {title} (move conflict)",
        id=id,
        profile=conflict.profile,
        run_id=conflict.run_id,
        step_id=conflict.step_id,
        source=ChangeSource(kind="step", name="library.move"),
        created_at=now,
    )


def _move_blocker(
    backend: LibraryBackend, conflict: MoveConflict, album_id: str, apply: Apply
) -> str | None:
    """Move the renamed album in the way into its new folder, unstamped. Planned after
    the title change so the journal holds the hashes of the retagged files."""
    moved = plan(backend, album_id, conflict.settings)
    if moved is None or moved.conflicts:
        return "; ".join(moved.conflicts) if moved else f"{album_id} is no longer in the library"
    if not moved.files:
        return None
    now = datetime.now(UTC)
    cs = file_changeset(
        moved,
        None,
        None,
        id=new_ulid(),
        profile=conflict.profile,
        run_id=conflict.run_id,
        step_id=conflict.step_id,
        source="library.move",
        now=now,
        rationale=f"Move {moved.label} out of the way: {moved.src_dir} -> {moved.dst_dir}",
    )
    return apply(cs)


def rename_first(
    backend: LibraryBackend,
    conflict: MoveConflict,
    rename: object,
    open_albums: Set[str],
    apply: Apply,
) -> str | None:
    """Recheck and apply the rename a retry carries (``{album_id, album}`` or ``None``).
    The run album gets a title ChangeSet (EDITION-RENAMES-10). The album in the way is
    checked with its new title first, then gets its title ChangeSet and its folder move
    with the conflict step's settings (-11). Each goes through the journal under the
    conflict's run, so Undo this run reverses them. Returns why it didn't happen in full;
    then the original move must not be tried."""
    if rename is None:
        return None
    try:
        wanted = MoveRename.model_validate(rename)
        run_plan, problem = _recheck(backend, conflict, wanted, open_albums)
        album = _album(backend, wanted.album_id) if run_plan is not None else None
        if run_plan is None or album is None:
            return problem or f"{wanted.album_id} is no longer in the library"
        if album.fields.get(TITLE) == wanted.album:
            return None
        blocker = wanted.album_id != conflict.album_id
        if blocker and (
            problem := _preview(backend, conflict, album, wanted.album, run_plan.dst_dir)
        ):
            return problem
        error = apply(
            _title_changeset(conflict, album, wanted.album, id=new_ulid(), now=datetime.now(UTC))
        )
        if error is None and blocker:
            error = _move_blocker(backend, conflict, album.id, apply)
    except (ValidationError, QueryError, TemplateError, CapabilityError) as exc:
        return str(exc)
    return f"rename to {wanted.album!r}: {error}" if error is not None else None


def refresh(
    backend: LibraryBackend, conflict: MoveConflict, plan: MovePlan | None, open_albums: Set[str]
) -> None:
    """A still-conflicted card shows the current folders, titles and album in the way
    (EDITION-RENAMES-12). Without a plan the card stays as it was."""
    if plan is not None:
        conflict.src_dir, conflict.dst_dir = plan.src_dir, plan.dst_dir
        conflict.rename = rename_offer(backend, plan, conflict.settings, open_albums)
