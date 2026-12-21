"""Checking and applying ChangeSets to a beets library (CHANGESET-2, -8, -10, -11).

Album-scoped changes are stored on the ``Album``, so beets carries them to the
album's items (``Album.store(inherit=True)``); item-scoped changes go on the
``Item``. Everything happens in one library transaction. What changed is found
by diffing the album and its items before and after, so fields beets changed on
its own (inheritance) are reported too. File tags are then written with beets'
writer; a failed write keeps the database change and is reported per item.
"""

from __future__ import annotations

import os
from collections.abc import Iterable
from typing import Any, Final

from beets.library import Album, Item, Library

from rifferr.artstore import ArtStore, art_problem
from rifferr.backends.beets import art as cover_files
from rifferr.backends.beets.snapshots import (
    ART_ADOPTED,
    album_id,
    item_id,
    parse_id,
    stored_fields,
)
from rifferr.core.changeset import (
    ApplyResult,
    ArtPlan,
    ChangeProblem,
    ChangeSet,
    Conflict,
    FieldEffect,
    TargetRef,
    WriteFailure,
    diff_effects,
    find_conflicts,
)
from rifferr.core.covers import ART_FIELD
from rifferr.core.snapshot import FieldValue

#: Bookkeeping fields a ChangeSet can't touch; computed fields are refused too.
READ_ONLY: Final = frozenset({"id", "path", "album_id", "mtime", "added", "artpath", ART_ADOPTED})


def load(lib: Library, ref: TargetRef) -> Item | Album | None:
    try:
        kind, number = parse_id(ref.id)
    except KeyError:
        return None
    if kind != ref.scope:
        return None
    return lib.get_album(number) if kind == "album" else lib.get_item(number)


def check(lib: Library, changes: ChangeSet, art: ArtStore | None = None) -> list[ChangeProblem]:
    problems: list[ChangeProblem] = []
    for t in changes.targets:
        obj = load(lib, t.target)
        if obj is None:
            problems.append(ChangeProblem(target=t.target, field="", message="not found"))
            continue
        model = type(obj)
        computed = set(model._getters())  # pyright: ignore[reportPrivateUsage]
        for c in t.changes:
            message: str | None = None
            if c.field == ART_FIELD:
                message = art_problem(t.target.scope, c.op, c.new, art)
                if message is None and c.op == "set" and isinstance(obj, Album):
                    message = _folder_problem(obj)
            elif c.field in READ_ONLY or c.field in computed:
                message = "read-only field"
            elif c.op == "set":
                message = _type_problem(model, c.field, c.new)
            if message is not None:
                problems.append(ChangeProblem(target=t.target, field=c.field, message=message))
    return problems


def _folder_problem(album: Album) -> str | None:
    try:
        folder = album.item_dir()
    except ValueError:
        return "the album has no items, so no folder for its cover"
    return None if os.path.isdir(folder) else "the album's folder doesn't exist"


def _type_problem(model: type[Item] | type[Album], field: str, value: FieldValue) -> str | None:
    wanted: Any = model._type(field).model_type  # pyright: ignore[reportPrivateUsage]
    if wanted is bool:
        ok = isinstance(value, bool)
    elif wanted is int:
        ok = isinstance(value, int) and not isinstance(value, bool)
    elif wanted is float:
        ok = isinstance(value, int | float) and not isinstance(value, bool)
    elif wanted is list:
        ok = isinstance(value, list)
    elif wanted is str:
        ok = isinstance(value, str)
    else:
        return f"field type {getattr(wanted, '__name__', wanted)} can't be set"
    if ok:
        return None
    return f"expects {getattr(wanted, '__name__', wanted)}, got {type(value).__name__}"


def fields_of(obj: Item | Album) -> dict[str, FieldValue]:
    """Stored fields as snapshots show them (no computed fields)."""
    return stored_fields(obj)


def apply(
    lib: Library,
    changes: ChangeSet,
    *,
    write_tags: bool,
    art: ArtStore | None,
    art_plans: list[ArtPlan],
) -> ApplyResult:
    """All or nothing in the library DB; call ``check`` first."""
    with lib.transaction():
        objects = {t.target: load(lib, t.target) for t in changes.targets}

        def current(ref: TargetRef) -> dict[str, FieldValue] | None:
            obj = objects.get(ref)
            return None if obj is None else fields_of(obj)

        conflicts = find_conflicts(changes, current)
        for plan in art_plans:
            for path in cover_files.conflicts(lib, [plan]):
                conflicts.append(
                    Conflict(
                        target=plan.target,
                        field=ART_FIELD,
                        expected=plan.before.sha256,
                        current=path,
                    )
                )
        if conflicts:
            return ApplyResult(applied=False, conflicts=conflicts)
        albums = _albums(lib, objects.values())
        before = _state(albums)
        for t in changes.targets:
            obj = objects[t.target]
            assert obj is not None, "check() refuses unknown targets"
            arts = [c for c in t.changes if c.field == ART_FIELD]
            for c in t.changes:
                if c.field == ART_FIELD:
                    continue
                if c.op == "delete":
                    if c.field in obj:
                        del obj[c.field]
                else:
                    obj[c.field] = c.new
            obj.store()  # Album.store() carries album fields to its items
            if arts:
                assert art is not None, "check() refuses art without a store"
                assert isinstance(obj, Album), "check() refuses art on items"
                cover_files.execute(obj, art, next(p for p in art_plans if p.target == t.target))
                obj.store(inherit=False)  # artpath and the adopted mark stay on the album
        reloaded = (lib.get_album(a.id) for a in albums if a.id is not None)
        albums = [a for a in reloaded if a is not None]
        after = _state(albums)
    effects: list[FieldEffect] = []
    for ref, fields in after.items():
        effects += diff_effects(ref, before.get(ref, {}), fields, ignore=READ_ONLY)
    # A filename-only change still needs an inverse even when both images have equal bytes.
    for plan in art_plans:
        if plan.before.sha256 == plan.after.sha256 and (plan.moves or plan.before != plan.after):
            effects.append(
                FieldEffect(
                    target=plan.target,
                    field=ART_FIELD,
                    before=plan.before.sha256,
                    after=plan.after.sha256,
                )
            )
    failures: list[WriteFailure] = []
    if write_tags:
        changed = {e.target.id for e in effects if e.target.scope == "item"}
        for album in albums:
            for item in album.items():
                if item_id(item) in changed:
                    failure = _write(item)
                    if failure is not None:
                        failures.append(failure)
    return ApplyResult(applied=True, effects=effects, write_failures=failures)


def _albums(lib: Library, objects: Iterable[Item | Album | None]) -> list[Album]:
    seen: dict[int, Album] = {}
    for obj in objects:
        album = obj if isinstance(obj, Album) else obj.get_album() if obj is not None else None
        if album is not None and album.id is not None:
            seen.setdefault(album.id, album)
    return list(seen.values())


def _state(albums: list[Album]) -> dict[TargetRef, dict[str, FieldValue]]:
    out: dict[TargetRef, dict[str, FieldValue]] = {}
    for album in albums:
        out[TargetRef(scope="album", id=album_id(album))] = fields_of(album)
        for item in album.items():
            out[TargetRef(scope="item", id=item_id(item))] = fields_of(item)
    return out


def _write(item: Item) -> WriteFailure | None:
    try:
        item.write()
        item.store()  # the new mtime, as beets' own try_sync does
    except Exception as exc:  # beets raises ReadError/WriteError (FileOperationError)
        return WriteFailure(
            target=TargetRef(scope="item", id=item_id(item)),
            path=os.fsdecode(item.path),
            error=str(exc),
        )
    return None
