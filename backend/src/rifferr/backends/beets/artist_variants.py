"""Artist variants in beets (F-ARTIST-VARIANTS): config, and the cached artist index.

    rifferr:
      artist_variants: artist-variants.yaml   # relative to the beets directory, or absolute

The index holds the distinct values of the rules' ``fields`` over the whole library, read
with one SQL query per table, and is reused while the library database (and its WAL file)
and the change counter are unchanged (ARTIST-VARIANTS-9). The counter is bumped by every
apply through this process, so a change is seen even when the file times are coarse.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import beets
from beets.library import Album, Item, Library

from rifferr.artist_variant_files import VariantFileError, load_rules
from rifferr.backends.beets.snapshots import ALBUM_PREFIX
from rifferr.core.artist_variants import (
    CREDIT_MBIDS,
    CREDIT_VALUES,
    MBID_FIELD,
    SORT_FIELD,
    ArtistIndex,
    ArtistRow,
    VariantRules,
    rows_of,
)

_log = logging.getLogger(__name__)


def rules_path(beetsdir: Path) -> Path | None:
    """The rules file ``rifferr.artist_variants`` names, or None (ARTIST-VARIANTS-1)."""
    section = beets.config["rifferr"]["artist_variants"]
    if not section.exists() or not section.get():
        return None
    path = Path(str(section.get())).expanduser()
    return path if path.is_absolute() else beetsdir / path


def rules(beetsdir: Path) -> tuple[Path, VariantRules] | None:
    path = rules_path(beetsdir)
    if path is None:
        return None
    found = load_rules(path)
    if found is None:
        raise VariantFileError(f"artist variants file {path} does not exist")
    return path, found


_changes: dict[str, int] = {}


def bump(db: Path) -> None:
    """A change was applied to ``db`` through this process."""
    _changes[str(db)] = _changes.get(str(db), 0) + 1


def _stat(path: Path) -> tuple[int, int] | None:
    try:
        st = path.stat()
    except FileNotFoundError:
        return None
    return st.st_mtime_ns, st.st_size


@dataclass
class _Cached:
    stamp: tuple[object, ...]
    index: ArtistIndex


_cache: dict[str, _Cached] = {}
#: Called with (values, seconds) after each rebuild (ARTIST-VARIANTS-16).
on_rebuilt: list[Callable[[int, float], None]] = []


def _columns(model: type[Album] | type[Item], name: str) -> str | None:
    fields: Any = model._fields  # pyright: ignore[reportPrivateUsage]
    return name if name in fields else None


def read_rows(lib: Library, rules: VariantRules) -> list[ArtistRow]:
    """Every configured field's rows over the library, one query per field."""
    rows: list[ArtistRow] = []
    for name in rules.fields:
        model: type[Album] | type[Item]
        if _columns(Album, name):
            model, table, id_col = Album, "albums", "id"
        elif _columns(Item, name):
            model, table, id_col = Item, "items", "album_id"
        else:
            _log.warning("artist variants: %s is not a fixed beets field; skipped", name)
            continue
        extra = list(
            dict.fromkeys(
                c
                for c in (
                    MBID_FIELD.get(name),
                    SORT_FIELD.get(name),
                    CREDIT_MBIDS.get(name),
                    CREDIT_VALUES.get(name),
                )
                if c and c != name
            )
        )
        extra = [c for c in extra if _columns(model, c)]
        cols = ", ".join([id_col, name, *extra])
        where = f" WHERE {id_col} IS NOT NULL" if id_col == "album_id" else ""
        with lib.transaction() as tx:
            found = tx.query(f"SELECT DISTINCT {cols} FROM {table}{where}")
        for raw in found:
            fields: dict[str, object] = {}
            for i, col in enumerate([name, *extra], start=1):
                value = raw[i]
                kind: Any = model._type(col)  # pyright: ignore[reportPrivateUsage]
                fields[col] = kind.from_sql(value) if value is not None else None
            rows += rows_of(fields, name, f"{ALBUM_PREFIX}{raw[0]}")  # the snapshot id
    return rows


def index(
    library: Callable[[], AbstractContextManager[Library]], db: Path, rules: VariantRules
) -> ArtistIndex:
    """The cached index, rebuilt when the database or the rules changed. ``library`` is
    opened only to rebuild (ARTIST-VARIANTS-9: a current index never reads the library)."""
    stamp = (id(rules), _stat(db), _stat(db.with_name(db.name + "-wal")), _changes.get(str(db)))
    cached = _cache.get(str(db))
    if cached is not None and cached.stamp == stamp:
        return cached.index
    start = time.monotonic()
    with library() as lib:
        built = ArtistIndex(rules, read_rows(lib, rules))
    seconds = time.monotonic() - start
    _cache[str(db)] = _Cached(stamp, built)
    _log.info("artist index: %d values in %.2fs", len(built), seconds)
    for hook in on_rebuilt:
        hook(len(built), seconds)
    return built
