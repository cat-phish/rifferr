"""The options a ``tags.choose`` step with ``options_from_variants`` offers
(F-ARTIST-VARIANTS ARTIST-VARIANTS-10 .. -12e). Built from the backend's variants of the
album's value; the tag changes to *other* albums, the folder moves and the memory writes
happen when the option is chosen (``worker/variants.py``)."""

from __future__ import annotations

import os
from collections.abc import Mapping, Sequence, Set
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from rifferr.backends.base import CapabilityError, LibraryBackend, QueryError, TemplateError
from rifferr.choice_memory import load_memory, lookup
from rifferr.choice_rules import RulesError, resolve_rules
from rifferr.core.artist_variants import (
    SORT_FIELD,
    ArtistVariant,
    PendingVariantRename,
    VariantRules,
)
from rifferr.core.choices import (
    ChoiceOffer,
    ChoicePreview,
    ChoiceReview,
    VariantCarry,
    VariantChoice,
    VariantMove,
)
from rifferr.core.moves import MoveSettings
from rifferr.core.selection import Selection
from rifferr.core.snapshot import AlbumSnapshot, FieldValue, label
from rifferr.tagscript.evaluator import run_script
from rifferr.tagscript.models import TagScript

#: Library albums named on a rename option (ARTIST-VARIANTS-12).
SHOWN_ALBUMS = 10


@dataclass
class VariantOffers:
    offers: list[ChoiceOffer] = field(default_factory=list[ChoiceOffer])
    suggested: str | None = None
    value: str | None = None


def _entries(value: FieldValue) -> list[str]:
    if isinstance(value, list):
        return [v for v in value if v.strip()]
    if value is None or str(value).strip() == "":
        return []
    return [str(value)]


def swapped(value: FieldValue, old: str, new: str) -> FieldValue:
    """The field's value with ``old`` spelled ``new``: matching entries of a list field, a
    single value only when it is ``old`` (a label such as "Collaboration" stays)."""
    if isinstance(value, list):
        return [new if v == old else v for v in value]
    return new if value == old else value


def album_fields(
    rules: VariantRules, field_name: str, fields: Mapping[str, FieldValue]
) -> list[str]:
    """The album fields a spelling changes in: the step's field, then the rules' other
    compared album fields (``albumartists`` next to ``albumartist``, ARTIST-VARIANTS-10)."""
    return list(dict.fromkeys([field_name, *(f for f in rules.fields if f in fields)]))


def _preview(
    backend: LibraryBackend, album: AlbumSnapshot, actions: list[dict[str, Any]]
) -> list[ChoicePreview]:
    if not actions:
        return []
    script = TagScript.model_validate({"idempotence": "off", "actions": actions})
    result = run_script(script, album, backend)
    return [
        ChoicePreview(
            target=d.target, field=d.field, before=d.before, after=d.after, deleted=d.deleted
        )
        for d in result.diffs()
    ]


def carry_preview(
    backend: LibraryBackend,
    rules: VariantRules,
    profile_dir: Path | None,
    carry_files: Sequence[str],
    old: str,
) -> list[VariantCarry]:
    """What is remembered under ``old`` and would move to the new spelling (-12e)."""
    out: list[VariantCarry] = []
    for name in carry_files:
        if profile_dir is None:
            break
        try:
            counts = lookup(load_memory(resolve_rules(profile_dir, name, must_exist=False)), old)
        except RulesError:
            continue
        if counts:
            out.append(VariantCarry(kind="remember", file=name, count=sum(counts.values())))
    if backend.artist_names().is_known(old):
        out.append(VariantCarry(kind="known_name"))
    key = rules.key(old)
    pairs = [p for p in backend.variant_memory().different if key in {rules.key(x) for x in p}]
    if pairs:
        out.append(VariantCarry(kind="different", count=len(pairs)))
    return out


def under(path: str, root: str) -> bool:
    try:
        return os.path.commonpath([os.path.realpath(path), os.path.realpath(root)]) == (
            os.path.realpath(root)
        )
    except ValueError:
        return False


def _in_library(album: AlbumSnapshot, roots: Sequence[str]) -> bool:
    """Whether ``album``'s files live inside any library root (ARTIST-VARIANTS-14a)."""
    if not roots:
        return False
    path = album.path or (
        os.path.dirname(album.items[0].path) if album.items and album.items[0].path else ""
    )
    return bool(path) and any(under(path, r) for r in roots)


def move_preview(
    backend: LibraryBackend,
    settings: MoveSettings,
    album_ids: Sequence[str],
    overrides: Mapping[str, FieldValue] | None,
    open_albums: Set[str] = frozenset(),
) -> tuple[list[VariantMove], list[str]]:
    """Folders a rename would move, and why it can't (ARTIST-VARIANTS-12b, -12d). An album
    of an unfinished run outside the library folder is only retagged: its own move step
    files it later."""
    roots = [settings.directory] if settings.directory else [str(d) for d in backend.library_dirs()]
    try:
        plans = backend.plan_moves(
            Selection(ids=tuple(album_ids), scope="album"),
            mode=settings.mode,
            formats=settings.formats,
            directory=Path(settings.directory) if settings.directory else None,
            artifacts=settings.artifacts,
            art_in_subfolders=settings.art_in_subfolders,
            overrides=overrides,
        )
    except (QueryError, TemplateError, CapabilityError) as exc:
        return [], [str(exc)]
    moves: list[VariantMove] = []
    problems: list[str] = []
    for plan in plans:
        problems += [f"{plan.label}: {c}" for c in plan.conflicts]
        if plan.src_dir and roots and not any(under(plan.src_dir, r) for r in roots):
            if plan.album.id not in open_albums:
                problems.append(f"{plan.label}: outside the library folder ({plan.src_dir})")
            continue
        if plan.files:
            moves.append(
                VariantMove(
                    album_id=plan.album.id,
                    label=plan.label,
                    src_dir=plan.src_dir,
                    dst_dir=plan.dst_dir,
                    files=len(plan.files),
                )
            )
    return moves, problems


def build(
    backend: LibraryBackend,
    album: AlbumSnapshot,
    field_name: str,
    *,
    move_settings: MoveSettings,
    move_step_id: str | None = None,
    carry_files: Sequence[str],
    profile_dir: Path | None,
    open_albums: Set[str] = frozenset(),
    pending_renames: Sequence[tuple[str, str, str]] = (),
) -> VariantOffers:
    """The variant options for one album; none when it has no variant of the field."""
    rules = backend.artist_variant_rules()
    found = backend.album_variants(album)
    out = VariantOffers()
    if rules is None or found is None:
        return out
    queued_pairs = {(f, old, new) for f, old, new in pending_renames}
    queued_olds = {(f, old): new for f, old, new in pending_renames}
    item_field = field_name not in album.fields  # an item field: "on all tracks"
    current = album.fields.get(field_name)
    fields = [] if item_field else album_fields(rules, field_name, album.fields)
    entries = (
        list(dict.fromkeys(e for i in album.items for e in _entries(i.fields.get(field_name))))
        if item_field
        else list(dict.fromkeys(e for f in fields for e in _entries(album.fields.get(f))))
    )
    out.value = "; ".join(entries) or None
    preferred = backend.variant_memory().preferred
    # The sort field goes with a scalar field: the library's sort name with its spelling,
    # this album's own with a rename (ARTIST-VARIANTS-10).
    sort_field = SORT_FIELD.get(field_name) if not isinstance(current, list) else None
    own_sort = album.fields.get(sort_field) if sort_field and not item_field else None
    own_sort = str(own_sort) if own_sort not in (None, "") else None
    pairs: list[list[str]] = []
    seen: set[tuple[str, str, str]] = set()
    library_uses: list[tuple[str, ArtistVariant]] = []

    def add(offer: ChoiceOffer, spelling: str) -> None:
        out.offers.append(offer)
        if out.suggested is None and preferred.get(rules.key(spelling)) == spelling:
            out.suggested = offer.key
            out.offers[-1] = offer.model_copy(update={"remembered": 1})

    def use(own: str, other: ArtistVariant, within: bool) -> None:
        if ("use", own, other.value) in seen:
            return
        seen.add(("use", own, other.value))
        sets: dict[str, Any] = {}
        if sort_field and other.sort and (item_field or current == own):
            sets[sort_field] = backend.escape_template(other.sort)
        if item_field:
            actions: list[dict[str, Any]] = [
                {"scope": "item",
                 "set": {field_name: backend.escape_template(other.value), **sets}}
            ]  # fmt: skip
            text = f"Use {other.value} on all tracks"
        else:
            for f in fields:
                old_value = album.fields.get(f)
                value = swapped(old_value, own, other.value)
                if value == old_value:
                    continue
                sets[f] = (
                    [backend.escape_template(v) for v in value]
                    if isinstance(value, list)
                    else backend.escape_template(str(value))
                )
            actions = [{"set": sets}]
            text = f"Use {other.value}"
        n = len(out.offers)
        offer_key = f"v{n}"
        add(
            ChoiceOffer(
                key=offer_key,
                label=text,
                actions=actions,
                preview=_preview(backend, album, actions),
                description=None if within else f"{other.albums} album(s) in the library",
                variant=VariantChoice(
                    kind="use",
                    field=field_name,
                    scope="item" if item_field else "album",
                    old=own,
                    new=other.value,
                    sort_field=sort_field if sort_field in sets else None,
                    sort=other.sort,
                    matched_by=other.matched_by,
                    ratio=other.ratio,
                    carry=carry_preview(backend, rules, profile_dir, carry_files, own),
                ),
            ),
            other.value,
        )
        if not within:
            library_uses.append((offer_key, other))

    for own in entries:
        for other in found.library.get(own, []):
            # ARTIST-VARIANTS-12h: another open lane already queued old -> new
            if (field_name, other.value, own) in queued_pairs:
                continue
            if (field_name, other.value) in queued_olds:
                continue
            use(own, other, within=False)
            pairs.append([own, other.value])
            if (
                item_field
                or ("rename", own, other.value) in seen
                or (field_name, own, other.value) in queued_pairs
            ):
                continue
            seen.add(("rename", own, other.value))
            # ARTIST-VARIANTS-12f: count/retag only albums holding the old spelling in an
            # album field (not track-artist-only matches), and plan moves only for albums
            # whose step field holds it.
            albums = backend.query(Selection(ids=tuple(other.album_ids), scope="album"))
            affected = [
                a
                for a in albums
                if any(
                    swapped(a.fields.get(f), other.value, own) != a.fields.get(f)
                    for f in album_fields(rules, field_name, a.fields)
                )
            ]
            if not affected:
                continue
            ids = [a.id for a in affected]
            shown = affected[:SHOWN_ALBUMS]
            holding = (
                []
                if isinstance(current, list)
                else [a.id for a in affected if a.fields.get(field_name) == other.value]
            )
            moves, problems = (
                move_preview(backend, move_settings, holding, {field_name: own}, open_albums)
                if holding
                else ([], [])
            )
            n = len(out.offers)
            add(
                ChoiceOffer(
                    key=f"v{n}",
                    label=f"Keep {own}, rename {len(ids)} album(s)",
                    description=f"{len(ids)} album(s) spelled {other.value} change to {own}; "
                    f"{len(moves)} folder(s) move",
                    variant=VariantChoice(
                        kind="rename",
                        field=field_name,
                        old=other.value,
                        new=own,
                        sort_field=sort_field if own_sort and current == own else None,
                        sort=own_sort if current == own else None,
                        matched_by=other.matched_by,
                        ratio=other.ratio,
                        album_ids=list(ids),
                        albums=[label(a) for a in shown],
                        moves=moves,
                        move_problems=problems,
                        move_settings=move_settings,
                        move_step_id=move_step_id,
                        carry=carry_preview(backend, rules, profile_dir, carry_files, other.value),
                    ),
                ),
                own,
            )
        for other in found.within.get(own, []):
            if other.value in entries:
                continue  # another entry of the same list field: not a spelling question
            use(own, other, within=True)
            pairs.append([own, other.value])
    # ARTIST-VARIANTS-14a: without a remembered preference, preselect a single unambiguous
    # key-matched library spelling whose files actually live in the library folder.
    if out.suggested is None and len(library_uses) == 1:
        offer_key, variant = library_uses[0]
        if variant.matched_by == "key":
            roots = (
                [move_settings.directory]
                if move_settings.directory
                else [str(d) for d in backend.library_dirs()]
            )
            candidate_albums = backend.query(Selection(ids=tuple(variant.album_ids), scope="album"))
            if any(_in_library(a, roots) for a in candidate_albums):
                out.suggested = offer_key
    if out.offers:
        out.offers.append(
            ChoiceOffer(
                key="vd",
                label="Different artists",
                description="Remember these names as different artists",
                variant=VariantChoice(
                    kind="different",
                    field=field_name,
                    old=entries[0] if entries else "",
                    new=", ".join(p[1] for p in pairs),
                    pairs=pairs,
                ),
            )
        )
    return out


def plan_pending_rename(
    backend: LibraryBackend,
    review: ChoiceReview,
    album: AlbumSnapshot,
    *,
    move_settings: MoveSettings,
    profile_dir: Path | None,
    open_albums: Set[str] = frozenset(),
    album_dst_dir: str | None = None,
) -> PendingVariantRename | None:
    """Re-plan a deferred library rename against the current library (LIBRARY-MOVE-20)."""
    offer = review.option(review.chosen) if review.chosen else None
    v = offer.variant if offer is not None else None
    if v is None or v.kind != "rename":
        return None
    rules = backend.artist_variant_rules()
    raw_albums = (
        backend.query(Selection(ids=tuple(v.album_ids), scope="album")) if v.album_ids else []
    )
    affected = [
        a
        for a in raw_albums
        if a.id != album.id
        and any(
            swapped(a.fields.get(f), v.old, v.new) != a.fields.get(f)
            for f in (album_fields(rules, v.field, a.fields) if rules else [v.field])
        )
    ]
    ids = [a.id for a in affected]
    shown = affected[:SHOWN_ALBUMS]
    holding = [
        a.id
        for a in affected
        if not isinstance(a.fields.get(v.field), list) and a.fields.get(v.field) == v.old
    ]
    settings = v.move_settings or move_settings
    moves, problems = (
        move_preview(backend, settings, holding, {v.field: v.new}, open_albums)
        if holding
        else ([], [])
    )
    if album_dst_dir:
        norm_dst = os.path.realpath(album_dst_dir)
        for m in moves:
            if m.dst_dir and os.path.realpath(m.dst_dir) == norm_dst:
                problems.append(
                    f"{m.label}: destination collides with this album ({album_dst_dir})"
                )
    carry = (
        carry_preview(backend, rules, profile_dir, review.variant_carry_files, v.old)
        if rules is not None
        else []
    )
    current_entries = _entries(album.fields.get(v.field))
    current_value = "; ".join(current_entries) or None
    spelling_changed = v.new not in current_entries
    return PendingVariantRename(
        review_id=review.id,
        variant_step_id=review.step_id,
        move_step_id=review.variant_rename_step_id or v.move_step_id or "",
        field=v.field,
        old=v.old,
        new=v.new,
        sort_field=v.sort_field,
        sort=v.sort,
        album_ids=ids,
        albums=[label(a) for a in shown],
        moves=moves,
        move_problems=problems,
        carry=carry,
        spelling_changed=spelling_changed,
        current_value=current_value,
    )


def plan_pending_renames(
    backend: LibraryBackend,
    reviews: Sequence[ChoiceReview],
    album: AlbumSnapshot,
    *,
    move_settings: MoveSettings,
    profile_dir: Path | None,
    open_albums: Set[str],
    album_dst_dir: str,
) -> list[PendingVariantRename]:
    """``plan_pending_rename`` for each review that has a rename to plan."""
    planned = (
        plan_pending_rename(
            backend,
            review,
            album,
            move_settings=move_settings,
            profile_dir=profile_dir,
            open_albums=open_albums,
            album_dst_dir=album_dst_dir,
        )
        for review in reviews
    )
    return [p for p in planned if p is not None]
