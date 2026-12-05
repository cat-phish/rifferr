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
from rifferr.core.selection import Selection
from rifferr.core.snapshot import FieldValue
from rifferr.engine.changesets import file_changeset, new_changeset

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


def _replaced(value: FieldValue, old: str, new: str) -> FieldValue:
    if isinstance(value, list):
        return [new if v == old else v for v in value]
    return new


def check_choosable(offer: ChoiceOffer | None) -> None:
    """A rename whose moves can't be planned can't be chosen (ARTIST-VARIANTS-12b)."""
    v = offer.variant if offer is not None else None
    if v is not None and v.kind == "rename" and v.move_problems:
        raise VariantError("this rename can't move every folder: " + "; ".join(v.move_problems))


def rename(ctx: VariantContext, review: ChoiceReview, v: VariantChoice) -> list[str]:
    """Retag the library albums spelled ``v.old`` (one ChangeSet), then move each one's
    folder with the ``move_with`` step's settings (ARTIST-VARIANTS-12, -12a). Returns the
    ChangeSet ids, tags first."""
    albums = ctx.backend.query(Selection(ids=tuple(v.album_ids), scope="album"))
    targets: list[TargetChange] = []
    for album in albums:
        old = album.fields.get(v.field)
        new = _replaced(old, v.old, v.new)
        changes = [FieldChange(field=v.field, op="set", old=old, new=new)] if new != old else []
        if v.sort_field and v.sort and album.fields.get(v.sort_field) != v.sort:
            changes.append(
                FieldChange(
                    field=v.sort_field, op="set", old=album.fields.get(v.sort_field), new=v.sort
                )
            )  # ARTIST-VARIANTS-10: the sort name goes with the spelling
        if changes:
            targets.append(
                TargetChange(target=TargetRef(scope="album", id=album.id), changes=changes)
            )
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
        step_id=review.step_id,
        source=ChangeSource(kind="step", name="tags.choose"),
        created_at=now,
    )
    error = ctx.apply(tags)
    if error is not None:
        raise VariantError(f"renaming the library albums: {error}")
    ids.append(tags.id)
    settings = v.move_settings
    if settings is None:
        return ids
    plans = ctx.backend.plan_moves(
        Selection(ids=tuple(t.target.id for t in targets), scope="album"),
        mode=settings.mode,
        formats=settings.formats,
        directory=Path(settings.directory) if settings.directory else None,
        artifacts=settings.artifacts,
    )
    for plan in plans:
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
            step_id=review.step_id,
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
