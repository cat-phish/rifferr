"""Plan cover filenames before journaling. Only apply the recorded moves."""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path

from beets import plugins
from beets.library import Album, Library

from rifferr.artstore import ArtStore
from rifferr.backends import localfs
from rifferr.backends.base import FileMoveError
from rifferr.backends.beets.snapshots import ART_ADOPTED, parse_id
from rifferr.core.changeset import (
    ArtMove,
    ArtPlan,
    ArtState,
    ChangeSet,
    FieldChange,
    FileEffect,
    TargetRef,
)
from rifferr.core.covers import ART_FIELD


def _hash(path: str) -> str | None:
    if os.path.islink(path):
        return None
    info = localfs.stat_hash(path)
    return info[1] if info else None


def _state(album: Album) -> ArtState:
    path = os.fsdecode(album.artpath) if album.artpath else None
    return ArtState(
        path=path, adopted=album.get(ART_ADOPTED) or None, sha256=_hash(path) if path else None
    )


def _own_image(folder: Path, image: Path, sha: str) -> Path | None:
    """Older proposals have only a hash. Prefer an exact selected name when supplied."""
    size = image.stat().st_size
    for path in sorted(folder.iterdir()):
        try:
            if (
                path != image
                and not path.is_symlink()
                and path.is_file()
                and path.stat().st_size == size
                and _hash(str(path)) == sha
            ):
                return path
        except OSError:
            continue
    return None


def _free_name(dest: Path, reserved: set[Path]) -> Path:
    candidate = dest.with_stem(dest.stem + "-original")
    n = 2
    while candidate in reserved or os.path.lexists(candidate):
        candidate = dest.with_stem(f"{dest.stem}-original-{n}")
        n += 1
    return candidate


def _plan(
    album: Album,
    ref: TargetRef,
    change: FieldChange,
    changes: ChangeSet,
    store: ArtStore,
    extensions: Mapping[str, str],
) -> ArtPlan:
    before = _state(album)
    folder = Path(os.fsdecode(album.item_dir()))
    current = Path(before.path) if before.path and before.sha256 else None
    moves: list[ArtMove] = []
    reserved: set[Path] = set()

    def move(src: Path | None, dst: Path | None, sha: str) -> None:
        if src != dst:
            moves.append(
                ArtMove(src=str(src) if src else None, dst=str(dst) if dst else None, sha256=sha)
            )
            if dst:
                reserved.add(dst)

    def destination(source: Path) -> Path:
        dest = Path(os.fsdecode(album.art_destination(os.fsencode(source))))
        if dest.parent != folder:
            raise ValueError("cover destination must be in the album folder")
        return dest

    if change.op == "delete":
        if current and current.parent == folder and before.sha256:
            back = current.with_name(before.adopted) if before.adopted else None
            move(current, back, before.sha256)
        return ArtPlan(
            target=ref,
            before=before,
            after=ArtState(path=None, adopted=None, sha256=None),
            moves=moves,
        )

    sha = str(change.new)
    image = store.find(sha)
    assert image is not None
    own = folder / change.art_source if change.art_source else _own_image(folder, image, sha)
    dest = destination(own or image)
    ext = extensions.get(dest.suffix[1:].lower())
    if ext:
        dest = dest.with_suffix("." + ext)
    if any(f.dst == str(dest) for f in changes.files):
        raise ValueError("the resized cover and its original need different names")
    reserved.add(dest)
    if current and current.parent == folder and current != own and before.sha256:
        # Only the resize step's verified copy makes a displaced cover redundant.
        kept = any(f.mode == "copy" and f.sha256 == before.sha256 for f in changes.files)
        if changes.source.name == "covers.resize" and not kept:
            kept = _own_image(folder, current, before.sha256) is not None
        backup = None
        if not kept and (before.adopted or current == dest):
            backup = _free_name(destination(current), reserved)
        move(current, backup, before.sha256)
    if dest != current and dest != own and os.path.lexists(dest):
        displaced = _hash(str(dest))
        if not displaced:
            raise ValueError(f"{dest} is not a regular cover file")
        move(dest, _free_name(dest, reserved), displaced)
    move(own, dest, sha)
    adopted = before.adopted if own == current else own.name if own else None
    after = ArtState(path=str(dest), adopted=adopted, sha256=sha)
    return ArtPlan(target=ref, before=before, after=after, moves=moves)


def plan(
    lib: Library, changes: ChangeSet, store: ArtStore, extensions: Mapping[str, str]
) -> list[ArtPlan]:
    result: list[ArtPlan] = []
    mapping = {k.lower(): v for k, v in extensions.items()}
    for ref, change in changes.field_changes():
        if change.field == ART_FIELD:
            album = lib.get_album(parse_id(ref.id)[1])
            assert album is not None
            result.append(_plan(album, ref, change, changes, store, mapping))
    return result


def conflicts(lib: Library, plans: list[ArtPlan]) -> list[str]:
    problems: list[str] = []
    for p in plans:
        album = lib.get_album(parse_id(p.target.id)[1])
        if album is None or _state(album) != p.before:
            problems.append(p.before.path or p.target.id)
        # The first use of each path determines what must exist before any move.
        expected: dict[str, str | None] = {}
        for m in p.moves:
            if m.src:
                expected.setdefault(m.src, m.sha256)
            if m.dst:
                expected.setdefault(m.dst, None)
        if p.after.path:
            expected.setdefault(p.after.path, p.after.sha256)
        for path, sha in expected.items():
            changed = os.path.lexists(path) if sha is None else _hash(path) != sha
            if changed:
                problems.append(path)
    return problems


def execute(album: Album, store: ArtStore, plan: ArtPlan) -> None:
    for m in plan.moves:
        if m.src and (_hash(m.src) != m.sha256 or store.put_file(Path(m.src)) != m.sha256):
            raise FileMoveError(f"{m.src} changed")
        stored = store.find(m.sha256)
        if not stored or _hash(str(stored)) != m.sha256:
            raise FileMoveError("missing or changed image in the art store")
        effect = FileEffect(
            target=plan.target,
            kind="artifact",
            src=m.src or str(stored),
            dst=m.dst or str(stored),
            size=stored.stat().st_size,
            sha256=m.sha256,
            mode="move" if m.src else "copy",
        )
        if m.dst:
            effect = localfs.copy_file(effect)
        if m.src and effect.state != "done":
            localfs.remove_source(effect)
    album.artpath = os.fsencode(plan.after.path) if plan.after.path else None
    if plan.after.adopted:
        album[ART_ADOPTED] = plan.after.adopted
    elif ART_ADOPTED in album:
        del album[ART_ADOPTED]
    if plan.after.path and not plan.after.adopted:
        plugins.send("art_set", album=album)
