"""Fast SQL and read-only beets operations for the Library hub (F-LIBRARY-HUB).

Lives inside ``rifferr.backends.beets`` — the only package allowed to import beets.
"""

from __future__ import annotations

import os
import sqlite3
from collections.abc import Sequence
from pathlib import Path
from typing import Any
from urllib.parse import quote

from beets import dbcore
from beets.dbcore.types import DurationType
from beets.library import Album, Item, Library

from rifferr.backends.base import FieldKind, QueryError
from rifferr.backends.beets.snapshots import ALBUM_PREFIX, ITEM_PREFIX
from rifferr.core.editions import LooseAlbum, LooseMatch, loose_groups, normalize_title
from rifferr.core.facts import DURATION_FACTS
from rifferr.core.library import (
    DriftedAlbum,
    DuplicateEntry,
    DuplicateGroup,
    DuplicateScope,
    FormatCount,
    LibraryAttention,
    LibraryStats,
    PathDriftResult,
    RecentAlbum,
    ValueQuery,
)
from rifferr.core.moves import PathFormat

_ID_CHUNK = 500


def is_uninitialized_db(db: Path) -> bool:
    """True when ``db`` does not exist yet, is zero bytes, or has no beets ``albums`` table
    (LIBRARY-HUB-1). Never creates or writes the file."""
    try:
        st = db.stat()
    except FileNotFoundError:
        return True
    except OSError:
        return False
    if st.st_size == 0:
        return True
    uri = f"file:{quote(str(db), safe='/')}?mode=ro"
    try:
        conn = sqlite3.connect(uri, uri=True, timeout=2.0)
        try:
            row = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='albums' LIMIT 1"
            ).fetchone()
            return row is None
        finally:
            conn.close()
    except sqlite3.OperationalError:
        # Permission error, WAL on RO mount, etc.: let library() report the exact cause.
        return False


def field_kinds(fields: Sequence[str]) -> dict[str, FieldKind]:
    """TAG-GRID-16: fields of beets' ``DurationType`` (``length``, and any plugin field
    typed so), on items or albums."""
    out: dict[str, FieldKind] = {}
    for field in fields:
        if field in DURATION_FACTS:  # REVIEW-CONTEXT-6
            out[field] = "duration"
            continue
        for model in (Item, Album):
            kind: Any = model._type(field)  # pyright: ignore[reportPrivateUsage]
            if isinstance(kind, DurationType):
                out[field] = "duration"
                break
    return out


def field_values(lib: Library | None, query: ValueQuery) -> list[str] | None:
    """Read only the requested column. Let beets decode its own list storage."""
    model = Album if query.scope == "album" else Item
    kind: Any = model._type(query.field)  # pyright: ignore[reportPrivateUsage]
    if kind.model_type not in (str, list):
        return None
    if lib is None:
        return []
    with lib.transaction() as tx:
        if query.field in model._fields:
            rows = tx.query(f'SELECT "{query.field}" FROM {model._table}')
        else:
            rows = tx.query(f"SELECT value FROM {model._flex_table} WHERE key = ?", (query.field,))
    return query.ranked(kind.from_sql(row[0]) for row in rows)


def batch_item_counts(lib: Library, album_numbers: list[int]) -> dict[int, int]:
    """Item count per album id in one SQL query per chunk (LIBRARY-HUB-2)."""
    counts: dict[int, int] = {}
    for start in range(0, len(album_numbers), _ID_CHUNK):
        chunk = album_numbers[start : start + _ID_CHUNK]
        marks = ",".join("?" for _ in chunk)
        with lib.transaction() as tx:
            rows = tx.query(
                f"SELECT album_id, COUNT(*) FROM items WHERE album_id IN ({marks}) "
                "GROUP BY album_id",
                chunk,
            )
        for aid, cnt in rows:
            if aid is not None:
                counts[int(aid)] = int(cnt)
    return counts


def _text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return os.fsdecode(value)
    return str(value)


def _album_label(artist: Any, album: Any, fallback: str) -> str:
    aa = _text(artist).strip()
    al = _text(album).strip()
    if aa and al:
        return f"{aa} - {al}"
    return al or aa or fallback


def library_stats(lib: Library, *, recent_limit: int = 15, plugins: list[str]) -> LibraryStats:
    """Summary stats via direct SQL aggregates, zero disk I/O (LIBRARY-HUB-4)."""
    with lib.transaction() as tx:
        album_row = tx.query(
            "SELECT COUNT(*), COUNT(DISTINCT NULLIF(TRIM(albumartist), '')) FROM albums"
        )[0]
        item_row = tx.query("SELECT COUNT(*), COALESCE(SUM(length), 0.0) FROM items")[0]
        fmt_rows = tx.query(
            "SELECT COALESCE(NULLIF(TRIM(format), ''), 'Unknown') AS fmt, "
            "COUNT(DISTINCT album_id), COUNT(*) "
            "FROM items GROUP BY fmt ORDER BY COUNT(*) DESC, fmt ASC"
        )
        # Check which genre column exists (beets 2.14 uses `genres`; older DBs may have `genre`).
        album_cols = {str(r[1]) for r in tx.query("PRAGMA table_info(albums)")}
        genre_expr = (
            "(genres IS NULL OR TRIM(genres) = '')"
            if "genres" in album_cols
            else "(genre IS NULL OR TRIM(genre) = '')"
        )
        attn_row = tx.query(
            "SELECT "
            "COALESCE(SUM(CASE WHEN artpath IS NULL OR artpath = '' OR artpath = X'' "
            "THEN 1 ELSE 0 END), 0), "
            "COALESCE(SUM(CASE WHEN year IS NULL OR year = 0 THEN 1 ELSE 0 END), 0), "
            f"COALESCE(SUM(CASE WHEN {genre_expr} THEN 1 ELSE 0 END), 0) "
            "FROM albums"
        )[0]
        recent_rows = tx.query(
            "SELECT a.id, a.albumartist, a.album, a.year, a.added, a.artpath, "
            "(SELECT i.format FROM items i WHERE i.album_id = a.id LIMIT 1) AS fmt, "
            "(SELECT COUNT(*) FROM items i WHERE i.album_id = a.id) AS cnt "
            "FROM albums a ORDER BY a.added DESC, a.id DESC LIMIT ?",
            (recent_limit,),
        )

    formats = [
        FormatCount(format=str(fmt), albums=int(a_cnt), items=int(i_cnt))
        for fmt, a_cnt, i_cnt in fmt_rows
    ]
    recent = [
        RecentAlbum(
            id=f"{ALBUM_PREFIX}{aid}",
            albumartist=_text(aa),
            album=_text(al),
            year=int(yr) if yr is not None and int(yr) > 0 else None,
            format=_text(fmt) or None,
            added=float(added) if added is not None else None,
            has_art=bool(artpath),
            item_count=int(cnt or 0),
        )
        for aid, aa, al, yr, added, artpath, fmt, cnt in recent_rows
    ]
    return LibraryStats(
        albums=int(album_row[0] or 0),
        artists=int(album_row[1] or 0),
        items=int(item_row[0] or 0),
        total_length=float(item_row[1] or 0.0),
        formats=formats,
        recent=recent,
        attention=LibraryAttention(
            missing_art=int(attn_row[0] or 0),
            missing_year=int(attn_row[1] or 0),
            missing_genre=int(attn_row[2] or 0),
        ),
        plugins=list(plugins),
        db_initialized=True,
    )


def find_duplicates(
    lib: Library,
    *,
    by: DuplicateScope,
    parts: list[str],
    limit: int,
    loose: LooseMatch | None = None,
) -> list[DuplicateGroup]:
    """Read-only duplicate scan by album artist+title, mb_albumid, or track (LIBRARY-HUB-5)."""
    try:
        if by == "item":
            items = list(lib.items(parts))
            return _item_duplicates(items, limit)
        albums = list(lib.albums(parts))
    except dbcore.InvalidQueryError as exc:
        raise QueryError(str(exc)) from exc
    return _album_duplicates(lib, albums, by=by, limit=limit, loose=loose or LooseMatch())


def _album_duplicates(
    lib: Library, albums: list[Album], *, by: DuplicateScope, limit: int, loose: LooseMatch
) -> list[DuplicateGroup]:
    buckets: dict[str, list[Album]] = {}
    if by == "loose":  # LIBRARY-EDITIONS-7
        rows = [
            LooseAlbum(
                id=str(a.id),
                albumartist=_text(a.get("albumartist")),
                album=_text(a.get("album")),
                mb_releasegroupid=_text(a.get("mb_releasegroupid")).strip(),
            )
            for a in albums
            if a.id is not None
        ]
        by_id = {str(a.id): a for a in albums}
        for ids in loose_groups(rows, loose):
            first = by_id[ids[0]]
            aa = _text(first.get("albumartist")).strip().lower()
            key = f"{aa} - {normalize_title(_text(first.get('album')), loose)}"
            while key in buckets:  # two groups normalizing alike can't share a key
                key += " +"
            buckets[key] = [by_id[i] for i in ids]
    for album in albums if by != "loose" else []:
        if by == "mb_albumid":
            key = _text(album.get("mb_albumid")).strip()
            if not key:
                continue
        else:
            aa = _text(album.get("albumartist")).strip().lower()
            al = _text(album.get("album")).strip().lower()
            if not aa or not al:
                continue
            key = f"{aa} - {al}"
        buckets.setdefault(key, []).append(album)

    dup_keys = [k for k, group in sorted(buckets.items()) if len(group) > 1][:limit]
    if not dup_keys:
        return []

    album_ids = [a.id for k in dup_keys for a in buckets[k] if a.id is not None]
    meta = _album_track_meta(lib, album_ids)
    out: list[DuplicateGroup] = []
    for key in dup_keys:
        entries: list[DuplicateEntry] = []
        for album in buckets[key]:
            aid = int(album.id) if album.id is not None else 0
            fmt, bitrate, path, cnt = meta.get(aid, (None, None, None, 0))
            yr = album.get("year")
            entries.append(
                DuplicateEntry(
                    id=f"{ALBUM_PREFIX}{aid}",
                    album_id=f"{ALBUM_PREFIX}{aid}",
                    label=_album_label(
                        album.get("albumartist"), album.get("album"), f"{ALBUM_PREFIX}{aid}"
                    ),
                    year=int(yr) if isinstance(yr, int) and yr > 0 else None,
                    format=fmt,
                    bitrate=bitrate,
                    path=path,
                    item_count=cnt,
                )
            )
        out.append(DuplicateGroup(key=key, entries=entries))
    return out


def _album_track_meta(
    lib: Library, album_ids: list[int]
) -> dict[int, tuple[str | None, int | None, str | None, int]]:
    """Batch format, bitrate, folder path, and track count per album via SQL."""
    meta: dict[int, tuple[str | None, int | None, str | None, int]] = {}
    for start in range(0, len(album_ids), _ID_CHUNK):
        chunk = album_ids[start : start + _ID_CHUNK]
        marks = ",".join("?" for _ in chunk)
        with lib.transaction() as tx:
            rows = tx.query(
                f"SELECT album_id, format, bitrate, path, COUNT(*) "
                f"FROM items WHERE album_id IN ({marks}) GROUP BY album_id",
                chunk,
            )
        for aid, fmt, bitrate, raw_path, cnt in rows:
            if aid is None:
                continue
            folder = os.path.dirname(_text(raw_path)) if raw_path else None
            meta[int(aid)] = (
                _text(fmt) or None,
                int(bitrate) if isinstance(bitrate, int) and bitrate > 0 else None,
                folder,
                int(cnt or 0),
            )
    return meta


def _item_duplicates(items: list[Item], limit: int) -> list[DuplicateGroup]:
    buckets: dict[str, list[Item]] = {}
    for item in items:
        artist = _text(item.get("artist")).strip().lower()
        title = _text(item.get("title")).strip().lower()
        if not artist or not title:
            continue
        key = f"{artist} - {title}"
        buckets.setdefault(key, []).append(item)

    out: list[DuplicateGroup] = []
    for key, group in sorted(buckets.items()):
        if len(group) < 2:
            continue
        entries: list[DuplicateEntry] = []
        for item in group:
            iid = int(item.id) if item.id is not None else 0
            aid = int(item.album_id) if item.album_id is not None else 0
            yr = item.get("year")
            br = item.get("bitrate")
            entries.append(
                DuplicateEntry(
                    id=f"{ITEM_PREFIX}{iid}",
                    album_id=f"{ALBUM_PREFIX}{aid}" if aid else "",
                    label=_album_label(
                        item.get("artist"), item.get("title"), f"{ITEM_PREFIX}{iid}"
                    ),
                    year=int(yr) if isinstance(yr, int) and yr > 0 else None,
                    format=_text(item.get("format")) or None,
                    bitrate=int(br) if isinstance(br, int) and br > 0 else None,
                    path=os.fsdecode(item.path) if item.path else None,
                    item_count=1,
                )
            )
        out.append(DuplicateGroup(key=key, entries=entries))
        if len(out) >= limit:
            break
    return out


def preview_path_drift(
    lib: Library,
    *,
    parts: list[str],
    limit: int,
    formats: Sequence[PathFormat] | None = None,
    directory: Path | None = None,
    in_library_only: bool = False,
) -> PathDriftResult:
    """Compare each album's current item paths with beets' ``item.destination()`` without
    moving or writing anything (LIBRARY-HUB-6). ``formats`` / ``directory`` replace beets'
    ``paths:`` / ``directory`` as in a ``library.move`` step; with ``in_library_only``,
    albums outside that folder go in ``outside`` (LIBRARY-HUB-24)."""
    try:
        albums = list(lib.albums(parts))
    except dbcore.InvalidQueryError as exc:
        raise QueryError(str(exc)) from exc
    music_dir = os.fsdecode(lib.directory)
    basedir = os.fsencode(str(directory)) if directory is not None else lib.directory
    root = os.path.normpath(os.fsdecode(basedir))
    pairs = [(f.query, f.format) for f in formats] if formats else None
    drifted: list[DriftedAlbum] = []
    outside: list[DriftedAlbum] = []
    truncated = False
    for album in albums:
        items = list(album.items())
        if not items:
            continue
        diff = 0
        first_cur: str | None = None
        first_exp: str | None = None
        for item in items:
            raw_cur = os.fsdecode(item.path)
            cur = os.path.normpath(
                raw_cur if os.path.isabs(raw_cur) else os.path.join(music_dir, raw_cur)
            )
            try:
                dest = item.destination(basedir=basedir, path_formats=pairs)
            except Exception as exc:  # a broken template or query in the rules
                raise QueryError(f"path format for {raw_cur}: {exc}") from exc
            exp = os.path.normpath(os.fsdecode(dest))
            if cur != exp:
                diff += 1
                if first_cur is None:
                    first_cur, first_exp = os.path.dirname(cur), os.path.dirname(exp)
        here = os.path.dirname(
            os.path.normpath(os.path.join(music_dir, os.fsdecode(items[0].path)))
        )
        aid = int(album.id) if album.id is not None else 0
        found = DriftedAlbum(
            id=f"{ALBUM_PREFIX}{aid}",
            label=_album_label(
                album.get("albumartist"), album.get("album"), f"{ALBUM_PREFIX}{aid}"
            ),
            current_dir=first_cur or here,
            expected_dir=first_exp or here,
            item_count=len(items),
            drifted_files=diff,
        )
        if in_library_only and os.path.commonpath([root, here]) != root:
            if len(outside) < limit:
                outside.append(found)
        elif diff > 0:
            if len(drifted) >= limit:
                truncated = True
                break
            drifted.append(found)
    return PathDriftResult(
        checked=len(albums),
        drifted=len(drifted),
        truncated=truncated,
        albums=drifted,
        outside=outside,
    )
