"""The worker's side of library renames a ``library.move`` card carries (S-LIBRARY-MOVE
LIBRARY-MOVE-20, F-EDITION-RENAMES EDITION-RENAMES-7): plan them with the album's move,
and run the edition renames before it, all or nothing.

The library copies are renamed and moved first, because the album often goes into the
folder a copy is leaving. When the album's own move then doesn't happen, ``roll_back``
undoes what the copies' renames changed, so no copy stays renamed without the move
it belonged to, and the renames wait for the next try.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

from rifferr.core.artist_variants import PendingVariantRename
from rifferr.core.changeset import ChangeSet, JournalEntry
from rifferr.core.edition_renames import PlannedEditionRename
from rifferr.core.ids import new_ulid
from rifferr.core.moves import MovePlan, MoveSettings
from rifferr.core.selection import Selection
from rifferr.core.snapshot import AlbumSnapshot
from rifferr.engine.changesets import EmitChange
from rifferr.engine.undo import UndoContext, undo_entry
from rifferr.steps import edition_moves, variant_offers

if TYPE_CHECKING:
    from rifferr.worker.process import Worker


def plans(
    w: Worker, run_id: str, step_id: str, album: AlbumSnapshot, plan: MovePlan,
    settings: MoveSettings,
) -> tuple[MovePlan, list[PendingVariantRename], list[PlannedEditionRename]]:  # fmt: skip
    """The pending library renames at this move, planned now: artist-variant ones
    (LIBRARY-MOVE-20) and edition ones (EDITION-RENAMES-7), with the album's plan."""
    open_albums = w.lanes.open_albums(run_id)
    name, kw = w.profile.name, {"album_id": album.id, "move_step_id": step_id}
    variant = variant_offers.plan_pending_renames(
        w.backend, w.choices.pending_variant_renames(name, run_id=run_id, **kw),
        album, move_settings=settings, profile_dir=w.profile.root,
        open_albums=open_albums, album_dst_dir=plan.dst_dir,
    )  # fmt: skip
    found = w.editions.with_pending_renames(name, **kw)
    if not found:
        return plan, variant, []
    plan, edition = edition_moves.for_move(w.backend, found, plan, settings, open_albums)
    return plan, variant, edition


def editions_first(w: Worker, cs: ChangeSet, emit: EmitChange, by: str | None) -> ChangeSet:
    """Retitle and move the library copies, then plan the album's own move again: its
    destination can change once a copy is renamed (beets' ``%aunique{}``). Returns the
    ChangeSet to apply (EDITION-RENAMES-7). Raises ValueError when the album's move must
    not go ahead; what the copies' renames changed is rolled back first."""
    if not cs.edition_renames or cs.replan is None or cs.album is None:
        return cs
    settings = MoveSettings.model_validate(cs.replan)
    apply = w._apply_now(emit, by)  # pyright: ignore[reportPrivateUsage]
    error = edition_moves.execute(
        w.backend, cs, settings, w.editions.get, w.editions.release, apply
    )
    if error is None:
        found = w._plan_moves(Selection(ids=(cs.album.id,), scope="album"), settings)  # pyright: ignore[reportPrivateUsage]
        error = "; ".join(found[0].conflicts) if found else "the album is gone"
        if not error and found[0].files != cs.files:
            cs = cs.model_copy(update={"files": found[0].files})
            w.changesets.update_proposed(cs)
    if error:
        raise ValueError("can't rename library albums: " + error + roll_back(w, cs, by))
    return cs


def not_moved(entry: JournalEntry | None) -> bool:
    """Whether the album's move left nothing to undo: refused, or failed at its first
    file. Then the copies' renames are rolled back; a partial move undoes with them."""
    return entry is None or entry.state not in ("applied", "partial")


def roll_back(w: Worker, cs: ChangeSet, by: str | None) -> str:
    """Undo, newest first, what the copies' edition renames changed for the move ``cs``
    that didn't happen, and put those renames back to pending. Returns "" or, when an
    undo stops (the copy changed meanwhile), a note on how to finish by hand."""
    reviews = w.editions.for_move_changeset(cs.id)
    if not reviews:
        return ""
    ctx = UndoContext(
        backend=w.backend, journal=w.journal, store=w.changesets, new_id=new_ulid,
        now=lambda: datetime.now(UTC), emitter_for=w._changeset_emitter, by=by,  # pyright: ignore[reportPrivateUsage]
    )  # fmt: skip
    entries = w._live_entries  # pyright: ignore[reportPrivateUsage]
    for entry_id in edition_moves.undo_order(reviews, cs.id, entries):
        if not undo_entry(entry_id, ctx).undone:
            return (
                f"; undoing the library renames stopped at journal entry {entry_id}:"
                " reopen the move step to undo the rest"
            )
    for review in reviews:
        for rename in review.renames:
            if rename.move_changeset_id == cs.id:
                rename.state, rename.applied_ids, rename.move_changeset_id = "pending", [], None
        w.editions.release(review)
    return "; the library renames were undone"


__all__ = ["editions_first", "not_moved", "plans", "roll_back"]
