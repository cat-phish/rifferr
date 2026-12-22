"""Pending edition renames at the named move (F-EDITION-RENAMES EDITION-RENAMES-7).

An applied Edition review leaves each library copy's new title waiting for the
``library.move`` step its ``move_with`` names. That move plans every copy again from the
current library (``for_move``), shows them on its review card, and never applies them
on its own. When the move is accepted, ``execute`` retitles each copy and then moves its
folder (two journal entries, title first, as for a move-conflict rename), before the run
album's own move: the run album often goes into the folder a copy is leaving.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Sequence, Set
from datetime import UTC, datetime

from rifferr.backends.base import CapabilityError, LibraryBackend, QueryError, TemplateError
from rifferr.core.changeset import ChangeSet, ChangeSource, FieldChange, TargetChange, TargetRef
from rifferr.core.edition_renames import PlannedEditionRename
from rifferr.core.edition_reviews import TITLE, EditionRename, EditionReview, from_ai
from rifferr.core.editions import EDITION_TASK
from rifferr.core.ids import new_ulid
from rifferr.core.moves import MovePlan, MoveSettings
from rifferr.core.selection import Selection
from rifferr.core.snapshot import AlbumSnapshot, label
from rifferr.engine.changesets import file_changeset, new_changeset
from rifferr.steps import move_renames
from rifferr.steps.variant_offers import under

#: Applies a ChangeSet through the engine (journal first); returns an error or None.
Apply = Callable[[ChangeSet], str | None]


def _album(backend: LibraryBackend, album_id: str) -> AlbumSnapshot | None:
    found = backend.query(Selection(ids=(album_id,), scope="album"))
    return found[0] if found else None


def _plan_one(
    backend: LibraryBackend,
    review: EditionReview,
    rename: EditionRename,
    settings: MoveSettings,
    open_albums: Set[str],
    taken: dict[str, str],
) -> PlannedEditionRename:
    base = PlannedEditionRename(
        review_id=review.id, album_id=rename.album_id, label=rename.label,
        old=rename.old, new=rename.new, ai=rename.ai,
    )  # fmt: skip
    try:
        album = _album(backend, rename.album_id)
        moved = move_renames.plan(backend, rename.album_id, settings, {TITLE: rename.new})
    except (QueryError, TemplateError, CapabilityError) as exc:
        return base.model_copy(update={"problems": [f"{rename.label}: {exc}"]})
    if album is None or moved is None:
        return base.model_copy(update={"problems": [f"{rename.label} is no longer in the library"]})
    name = label(album)
    current = album.fields.get(TITLE)
    problems = [f"{name}: {c}" for c in moved.conflicts]
    if current not in (rename.old, rename.new):
        problems.append(f"{name}: the title changed to {current!r} since the edition review")
    roots = [settings.directory] if settings.directory else [str(d) for d in backend.library_dirs()]
    if any(not any(under(i.path, r) for r in roots) for i in album.items):
        problems.append(f"{name} has files outside {', '.join(roots)}")
    if album.id in open_albums:
        problems.append(f"{name} is in an unfinished run")
    dst = os.path.realpath(moved.dst_dir) if moved.dst_dir else ""
    if dst and dst in taken:
        problems.append(f"{name}: its new folder {moved.dst_dir} is also {taken[dst]}'s")
    if dst:
        taken.setdefault(dst, name)
    return base.model_copy(
        update={
            "label": name,
            "current": current if isinstance(current, str) else None,
            "src_dir": moved.src_dir,
            "dst_dir": moved.dst_dir,
            "problems": problems,
        }
    )


def _leaving(line: str, renames: Sequence[PlannedEditionRename]) -> bool:
    """Whether a conflict line of the album's plan is only a copy that moves out first.
    shortcut: matches ``check_conflicts``' "already exists" wording; a typed conflict
    kind would be sturdier if more callers need this."""
    return "already exists" in line and any(
        r.moves() and r.src_dir and r.src_dir in line for r in renames
    )


def for_move(
    backend: LibraryBackend,
    reviews: Sequence[EditionReview],
    plan: MovePlan,
    settings: MoveSettings,
    open_albums: Set[str],
) -> tuple[MovePlan, list[PlannedEditionRename]]:
    """Plan the pending renames of ``reviews`` (the run album's, for this move step)
    against the current library. Returns the album's plan without the conflicts that only
    a copy moving out of its destination causes, and the planned renames. ``open_albums``
    are albums with an unfinished lane; the run album is left out here."""
    taken = {os.path.realpath(plan.dst_dir): plan.label} if plan.dst_dir else {}
    others = open_albums - {plan.album.id}
    renames = [
        _plan_one(backend, review, rename, settings, others, taken)
        for review in reviews
        for rename in review.renames
        if rename.state == "pending"
    ]
    if renames and plan.conflicts and not any(r.problems for r in renames):
        plan = plan.model_copy(
            update={"conflicts": [c for c in plan.conflicts if not _leaving(c, renames)]}
        )
    return plan, renames


def _title_changeset(
    review: EditionReview, album: AlbumSnapshot, rename: EditionRename, step_id: str | None
) -> ChangeSet:
    """A copy's title ChangeSet under the move step; an AI suffix keeps its provenance."""
    suffix = rename.new[len(rename.old) :] if rename.new.startswith(rename.old) else ""
    reason = from_ai(review.verdict, rename.album_id, suffix) if rename.ai else None
    change = FieldChange(field=TITLE, op="set", old=album.fields.get(TITLE), new=rename.new)
    return new_changeset(
        [TargetChange(target=TargetRef(scope="album", id=album.id), changes=[change])],
        reason or f"Edition review: {label(album)} -> {rename.new}",
        id=new_ulid(),
        profile=review.profile,
        run_id=review.run_id,
        step_id=step_id,
        source=ChangeSource(kind="ai", name=EDITION_TASK)
        if reason is not None
        else ChangeSource(kind="step", name="library.editions"),
        created_at=datetime.now(UTC),
        ai_input=review.verdict.ai_request if reason is not None else None,
    )


def _run_one(
    backend: LibraryBackend,
    review: EditionReview,
    rename: EditionRename,
    cs: ChangeSet,
    settings: MoveSettings,
    apply: Apply,
) -> str | None:
    album = _album(backend, rename.album_id)
    if album is None:
        return "no longer in the library"
    rename.move_changeset_id = cs.id
    current = album.fields.get(TITLE)
    if current != rename.new:
        if current != rename.old:
            return f"the title changed to {current!r} since the edition review"
        title = _title_changeset(review, album, rename, cs.step_id)
        rename.applied_ids.append(title.id)  # kept even when it fails: undo finds its entry
        if (error := apply(title)) is not None:
            return error
    moved = move_renames.plan(backend, album.id, settings)
    if moved is None or moved.conflicts:
        return "; ".join(moved.conflicts) if moved else "no longer in the library"
    if moved.files:
        folder = file_changeset(
            moved, None, None, id=new_ulid(), profile=review.profile, run_id=review.run_id,
            step_id=cs.step_id or review.move_with, source="library.move",
            now=datetime.now(UTC),
            rationale=f"Move {moved.label} for its new title: {moved.src_dir} -> {moved.dst_dir}",
        )  # fmt: skip
        rename.applied_ids.append(folder.id)
        if (error := apply(folder)) is not None:
            return error
    rename.state = "applied"
    return None


def execute(
    backend: LibraryBackend,
    cs: ChangeSet,
    settings: MoveSettings,
    get: Callable[[str], EditionReview | None],
    save: Callable[[EditionReview], None],
    apply: Apply,
) -> str | None:
    """Retitle and move each copy in ``cs.edition_renames`` (EDITION-RENAMES-7), saving
    each review as it goes so a stop part way is recoverable: a rename that already ran
    is skipped next time. Returns why one didn't happen in full; then the run album's
    move must not go ahead."""
    for planned in cs.edition_renames:
        review = get(planned.review_id)
        if review is None:
            return f"edition review {planned.review_id} is gone"
        rename = next(
            (r for r in review.renames if r.album_id == planned.album_id and r.state == "pending"),
            None,
        )
        if rename is None:
            continue
        try:
            error = _run_one(backend, review, rename, cs, settings, apply)
        except (QueryError, TemplateError, CapabilityError) as exc:
            error = str(exc)
        save(review)
        if error is not None:
            return f"{rename.label}: {error}"
    return None


def undo_order(
    reviews: Sequence[EditionReview], move_id: str, entries: Callable[[str], list[str]]
) -> list[str]:
    """The journal entries the copies' renames made with the move ``move_id``, newest
    first: undone after the run album's move, which may sit in a copy's old folder."""
    order: list[str] = []
    for review in reversed(reviews):
        for rename in reversed(review.renames):
            if rename.move_changeset_id == move_id:
                for cs_id in reversed(rename.applied_ids):
                    order += reversed(entries(cs_id))
    return order


def forget(
    reviews: Sequence[EditionReview], move_id: str, save: Callable[[EditionReview], None]
) -> None:
    """After the undo: the copies' renames are dropped, like an artist-variant rename's."""
    for review in reviews:
        for rename in review.renames:
            if rename.move_changeset_id == move_id:
                rename.state, rename.applied_ids, rename.move_changeset_id = "dropped", [], None
        save(review)


__all__ = ["execute", "for_move", "forget", "undo_order"]
