"""Move planning and library path updates for BeetsBackend (S-LIBRARY-MOVE).

Destinations come from beets itself: ``Item.destination()`` with the profile's ``paths:``
(or the step's ``paths``), ``replace:`` rules and template functions, and
``Album.art_destination()`` for the cover (LIBRARY-MOVE-3). File copies live in
``rifferr.backends.localfs``.
"""

from __future__ import annotations

import os
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path

from beets.library import Album, Item, Library

from rifferr.backends import localfs
from rifferr.backends.base import TemplateError
from rifferr.backends.beets import templates
from rifferr.backends.beets.snapshots import ALBUM_PREFIX, album_id, item_id, parse_id
from rifferr.core.changeset import FileEffect, FileMode, TargetRef
from rifferr.core.moves import (
    ArtifactRule,
    MovePlan,
    PathFormat,
    Tracked,
    album_folder,
    build_plan,
    check_conflicts,
    shared_folders,
)
from rifferr.core.snapshot import AlbumSnapshot, FieldValue, label


def _real(path: bytes | str) -> str:
    return os.path.realpath(os.fsdecode(path))


def _destination(item: Item, basedir: bytes, formats: list[tuple[str, str]] | None) -> str:
    with templates.capture() as failures:
        try:
            dst = item.destination(basedir=basedir, path_formats=formats)
        except Exception as exc:  # broken template or query
            raise TemplateError(f"path format for {os.fsdecode(item.path)}: {exc}") from exc
    if failures:
        raise TemplateError(f"path format for {os.fsdecode(item.path)}: {failures[0]}")
    return _real(dst)


def plan(
    lib: Library,
    albums: Iterable[Album],
    *,
    mode: FileMode,
    formats: Sequence[PathFormat] | None,
    directory: Path | None,
    artifacts: Sequence[ArtifactRule],
    art_in_subfolders: bool = False,
    overrides: Mapping[str, FieldValue] | None = None,
) -> list[MovePlan]:
    basedir = os.fsencode(str(directory)) if directory is not None else lib.directory
    root = _real(basedir)
    pairs = [(f.query, f.format) for f in formats] if formats else None
    # A preview (overrides) is never journaled or applied: sizes only, no file is read.
    stat = localfs.stat_hash if overrides is None else localfs.stat_size
    plans: list[MovePlan] = []
    for album in albums:
        ref = TargetRef(scope="album", id=album_id(album))
        fields = {k: album.get(k) for k in ("albumartist", "album")}
        album_label = label(AlbumSnapshot(id=ref.id, path=None, fields=fields))
        tracked: list[Tracked] = []
        problems: list[str] = []
        for item in album.items():
            if overrides:  # in memory only: a preview, never stored (ARTIST-VARIANTS-12b)
                # Paths read album fields from the item's cached album, which beets
                # re-reads when it is dirty or after a commit: set the values and mark
                # them clean (never stored; a preview commits nothing).
                cached: Album | None = item._cached_album  # pyright: ignore[reportPrivateUsage]
                for name, value in overrides.items():
                    item[name] = value
                    if cached is not None:
                        cached[name] = value
                if cached is not None:
                    cached.clear_dirty()
            try:
                dst = _destination(item, basedir, pairs)
            except TemplateError as exc:
                problems.append(str(exc))
                continue
            tracked.append(
                (TargetRef(scope="item", id=item_id(item)), "item", _real(item.path), dst)
            )
        if problems or not tracked:
            plans.append(
                MovePlan(
                    album=ref,
                    label=album_label,
                    src_dir="",
                    dst_dir="",
                    conflicts=problems or ["the album has no items"],
                )
            )
            continue
        if album.artpath:
            item_dir = os.fsencode(album_folder(d for _, _, _, d in tracked))
            art_dst = _real(album.art_destination(album.artpath, item_dir))
            tracked.append((ref, "art", _real(album.artpath), art_dst))
        plans.append(
            build_plan(
                ref,
                album_label,
                tracked,
                mode=mode,
                artifacts=artifacts,
                art_in_subfolders=art_in_subfolders,
                list_files=localfs.list_files,
                stat=stat,
            )
        )
    plans = shared_folders(plans)
    return check_conflicts(plans, root, exists=os.path.lexists, is_dir=os.path.isdir)


def set_paths(lib: Library, effects: Sequence[FileEffect]) -> None:
    """Point items and album art at their new files (library only, no file is touched)."""
    with lib.transaction():
        for e in effects:
            if not e.tracked:
                continue
            kind, number = parse_id(e.target.id)
            obj: Item | Album | None = (
                lib.get_item(number) if e.kind == "item" else lib.get_album(number)
            )
            if obj is None:
                raise KeyError(f"{e.target.id} is no longer in the library")
            if e.kind == "item":
                assert isinstance(obj, Item)
                assert kind == "item"
                obj.path = os.fsencode(e.dst)
            else:
                assert isinstance(obj, Album)
                assert kind == "album"
                obj.artpath = os.fsencode(e.dst)
            obj.store()


def albums_in(lib: Library, folder: str) -> list[str]:
    """Albums with an item file inside ``folder`` (EDITION-RENAMES-9). beets stores paths
    as bytes, relative to the library directory for files inside it."""
    music = os.path.normpath(os.fsdecode(lib.directory))
    real = os.path.realpath(folder)
    prefixes = {os.fsencode(os.path.join(p, "")) for p in (folder, real)}
    for p in (folder, real):
        rel = os.path.relpath(p, music)
        if rel != "." and not rel.startswith(".."):
            prefixes.add(os.fsencode(os.path.join(rel, "")))
    # shortcut: prefix match on stored paths; an item reached through a linked parent
    # folder isn't found, so the card offers only the first rename. Upgrade if needed.
    where = " OR ".join("substr(path, 1, ?) = ?" for _ in prefixes)
    args = [x for prefix in sorted(prefixes) for x in (len(prefix), prefix)]
    with lib.transaction() as tx:
        rows = tx.query(
            f"SELECT DISTINCT album_id FROM items WHERE album_id IS NOT NULL AND ({where})", args
        )
    return sorted(f"{ALBUM_PREFIX}{row[0]}" for row in rows)
