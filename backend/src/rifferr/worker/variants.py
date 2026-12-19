"""Choosing an artist-variant option (F-ARTIST-VARIANTS ARTIST-VARIANTS-12 .. -13, -12e):
the rename's tag ChangeSet over library albums and its folder moves, the variant memory,
and carrying what is remembered under the old spelling to the new one. Every write is
recorded as a ``VariantEdit`` so undoing the decision puts it back."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from rifferr.backends.base import LibraryBackend
from rifferr.choice_memory import load_memory, lookup, record
from rifferr.choice_rules import RulesError, resolve_rules
from rifferr.core.artist_variants import VariantRules
from rifferr.core.changeset import ChangeSet, ChangeSource, FieldChange, TargetChange, TargetRef
from rifferr.core.choices import ChoiceOffer, ChoiceReview, VariantChoice, VariantEdit
from rifferr.core.ids import new_ulid
from rifferr.core.moves import MoveSettings
from rifferr.core.selection import Selection
from rifferr.engine.changesets import file_changeset, new_changeset
from rifferr.engine.choices import ChoiceDecisionError
from rifferr.steps.variant_offers import album_fields, swapped, under

#: Applies a ChangeSet through the engine (journal first); returns an error or None.
Apply = Callable[[ChangeSet], str | None]


class VariantError(ValueError):
    """The variant option can't be applied as chosen."""


@dataclass
class VariantContext:
    backend: LibraryBackend
    profile_root: Path
    apply: Apply
    log: Callable[[str, str], None]  # (stream, line)


def check_choosable(offer: ChoiceOffer | None) -> None:
    """A rename whose moves can't be planned can't be chosen (ARTIST-VARIANTS-12b)."""
    v = offer.variant if offer is not None else None
    if v is not None and v.kind == "rename" and v.move_problems:
        raise VariantError("this rename can't move every folder: " + "; ".join(v.move_problems))


def check_different(offer: ChoiceOffer | None, pairs: list[list[str]]) -> None:
    """Picked pairs of a "Different artists" option: at least one, each one it offers
    (ARTIST-VARIANTS-13)."""
    v = offer.variant if offer is not None else None
    if v is None or v.kind != "different":
        raise ChoiceDecisionError("different pairs go with a Different artists option")
    if not pairs:
        raise ChoiceDecisionError("pick at least one pair of different artists")
    offered = [list(p) for p in v.pairs]
    if any(list(p) not in offered for p in pairs):
        raise ChoiceDecisionError("a pair the option doesn't offer")


def picked(v: VariantChoice, pairs: object) -> VariantChoice:
    """The option with only the picked pairs, when the decision named some."""
    if v.kind != "different" or not isinstance(pairs, list):
        return v
    chosen = [[str(x) for x in p] for p in pairs if isinstance(p, list)]
    return v.model_copy(update={"pairs": [p for p in v.pairs if list(p) in chosen]})


def rename(
    ctx: VariantContext,
    review: ChoiceReview,
    v: VariantChoice,
    *,
    step_id: str | None = None,
    move_settings: MoveSettings | None = None,
    exclude_album_id: str | None = None,
) -> list[str]:
    """Retag the library albums spelled ``v.old`` (one ChangeSet), then move each one's
    folder with the ``move_with`` step's settings (ARTIST-VARIANTS-12, -12a, -12h). Returns
    the ChangeSet ids, tags first."""
    target_step = step_id or review.step_id
    ids_to_query = tuple(aid for aid in v.album_ids if aid != exclude_album_id)
    albums = ctx.backend.query(Selection(ids=ids_to_query, scope="album")) if ids_to_query else []
    rules = ctx.backend.artist_variant_rules()
    targets: list[TargetChange] = []
    moved_ids: list[str] = []
    for album in albums:
        fields = album_fields(rules, v.field, album.fields) if rules else [v.field]
        changes: list[FieldChange] = []
        own_scalar_changed = False
        for f in fields:
            old = album.fields.get(f)
            new = swapped(old, v.old, v.new)
            if new != old:
                changes.append(FieldChange(field=f, op="set", old=old, new=new))
                if f == v.field and not isinstance(old, list):
                    own_scalar_changed = True
        own_changed = any(c.field == v.field for c in changes)
        if v.sort_field and v.sort and own_changed and album.fields.get(v.sort_field) != v.sort:
            changes.append(
                FieldChange(
                    field=v.sort_field, op="set", old=album.fields.get(v.sort_field), new=v.sort
                )
            )  # ARTIST-VARIANTS-10: the sort name goes with the spelling
        if changes:
            targets.append(
                TargetChange(target=TargetRef(scope="album", id=album.id), changes=changes)
            )
            if own_scalar_changed:
                moved_ids.append(album.id)
    ids: list[str] = []
    if not targets:
        return ids
    now = datetime.now(UTC)
    tags = new_changeset(
        targets,
        f"Rename {v.old} to {v.new} (artist variants, chosen in review)",
        id=new_ulid(),
        profile=review.profile,
        run_id=review.run_id,
        step_id=target_step,
        source=ChangeSource(kind="step", name="tags.choose"),
        created_at=now,
    )
    error = ctx.apply(tags)
    if error is not None:
        raise VariantError(f"renaming the library albums: {error}")
    ids.append(tags.id)
    settings = move_settings or v.move_settings
    if settings is None or not moved_ids:
        return ids
    plans = ctx.backend.plan_moves(
        Selection(ids=tuple(moved_ids), scope="album"),
        mode=settings.mode,
        formats=settings.formats,
        directory=Path(settings.directory) if settings.directory else None,
        artifacts=settings.artifacts,
        art_in_subfolders=settings.art_in_subfolders,
    )
    roots = (
        [settings.directory] if settings.directory else [str(d) for d in ctx.backend.library_dirs()]
    )
    for plan in plans:
        if plan.src_dir and roots and not any(under(plan.src_dir, r) for r in roots):
            # ARTIST-VARIANTS-12d: an album still in the pipeline; its own move files it
            ctx.log("info", f"{plan.label}: retagged only, not in the library folder yet")
            continue
        if plan.conflicts:  # changed since the card was made: the tags stay, reported
            for c in plan.conflicts:
                ctx.log("error", f"{plan.label}: not moved: {c}")
            continue
        if not plan.files:
            continue
        moved = file_changeset(
            plan,
            None,
            None,
            id=new_ulid(),
            profile=review.profile,
            run_id=review.run_id,
            step_id=target_step,
            source="library.move",
            now=datetime.now(UTC),
        )
        ctx.log(
            "info", f"{settings.mode} {len(plan.files)} files: {plan.src_dir} -> {plan.dst_dir}"
        )
        error = ctx.apply(moved)
        if error is not None:
            ctx.log("error", f"{plan.label}: {error}")
        ids.append(moved.id)
    return ids


def carry(ctx: VariantContext, review: ChoiceReview, old: str, new: str) -> list[VariantEdit]:
    """Move what is remembered under ``old`` to ``new`` (ARTIST-VARIANTS-12e)."""
    if not old or not new or old == new:
        return []
    edits: list[VariantEdit] = []
    for name in review.variant_carry_files:
        try:
            path = resolve_rules(ctx.profile_root, name, must_exist=False)
            counts = dict(lookup(load_memory(path), old))
            if old.casefold() == new.casefold() or not counts:
                continue
            for label, n in counts.items():
                record(path, new, label, n)
                record(path, old, label, -n)
        except (RulesError, OSError) as exc:
            ctx.log("error", f"{name}: {exc}")
            continue
        edits.append(VariantEdit(kind="remember", file=name, old=old, new=new, counts=counts))
    backend = ctx.backend
    if backend.artist_names().is_known(old):
        try:
            backend.remove_artist_name(old)
            backend.add_artist_name(new)
            edits.append(VariantEdit(kind="known_name", old=old, new=new))
        except ValueError as exc:
            ctx.log("error", f"known artist names: {exc}")
    rules = backend.artist_variant_rules()
    if rules is not None:
        key = rules.key(old)
        pairs = [p for p in backend.variant_memory().different
                 if key in {rules.key(x) for x in p}]  # fmt: skip
        if pairs:
            moved = [[new if rules.key(x) == key else x for x in p] for p in pairs]
            if moved != pairs:
                try:
                    backend.edit_variant_memory(different=[(a, b) for a, b in pairs], remove=True)
                    backend.edit_variant_memory(different=[(a, b) for a, b in moved])
                    edits.append(VariantEdit(kind="different", old=old, new=new, pairs=pairs))
                except ValueError as exc:
                    ctx.log("error", f"artist variants memory: {exc}")
    return edits


def remember(
    ctx: VariantContext, v: VariantChoice, rules: VariantRules | None
) -> list[VariantEdit]:
    """``different`` pairs, or the chosen spelling (ARTIST-VARIANTS-13)."""
    backend = ctx.backend
    try:
        if v.kind == "different":
            pairs = [(a, b) for a, b in v.pairs]
            if backend.edit_variant_memory(different=pairs):
                return [VariantEdit(kind="different", pairs=[list(p) for p in pairs])]
            return []
        spelling = v.new
        if rules is None:
            return []
        key = rules.key(spelling)
        previous = backend.variant_memory().preferred.get(key, "")
        if backend.edit_variant_memory(preferred={key: spelling}):
            return [VariantEdit(kind="preferred", old=previous, new=spelling, file=key)]
    except ValueError as exc:  # no memory file: the decision stands, nothing remembered
        ctx.log("info", f"artist variants memory: {exc}")
    return []


def undo(ctx: VariantContext, edits: list[VariantEdit]) -> None:
    """Put back every memory write of a decision, newest first (ARTIST-VARIANTS-12e, -13)."""
    backend = ctx.backend
    for e in reversed(edits):
        try:
            if e.kind == "remember" and e.file is not None:
                path = resolve_rules(ctx.profile_root, e.file, must_exist=False)
                for label, n in e.counts.items():
                    record(path, e.new, label, -n)
                    record(path, e.old, label, n)
            elif e.kind == "known_name":
                backend.remove_artist_name(e.new)
                backend.add_artist_name(e.old)
            elif e.kind == "different" and e.old:  # carried pairs: back to the old spelling
                rules = backend.artist_variant_rules()
                if rules is None:
                    continue
                old_key = rules.key(e.old)
                moved = [[e.new if rules.key(x) == old_key else x for x in p] for p in e.pairs]
                backend.edit_variant_memory(different=[(a, b) for a, b in moved], remove=True)
                backend.edit_variant_memory(different=[(a, b) for a, b in e.pairs])
            elif e.kind == "different":
                backend.edit_variant_memory(different=[(a, b) for a, b in e.pairs], remove=True)
            elif e.kind == "preferred" and e.file is not None:
                backend.edit_variant_memory(preferred={e.file: e.new}, remove=True)
                if e.old:
                    backend.edit_variant_memory(preferred={e.file: e.old})
        except (RulesError, OSError, ValueError) as exc:
            ctx.log("error", f"undo artist variants memory: {exc}")
