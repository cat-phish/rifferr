"""FakeBackend: an in-memory LibraryBackend for engine and step tests (BACKEND-6, -7).

It reads no files and imports nothing real. Plugin authors can use it to test
their own steps.

Supported query subset (beets semantics), space-separated terms are ANDed:

- ``field:value``  string fields: case-insensitive substring; list fields: any
  element; int/float fields: exact number or ``a..b`` range; bool fields:
  ``true``/``false`` (also ``1``/``0``, ``yes``/``no``)
- ``field::regex`` Python regex search, case-sensitive
- ``^term``        negation
- quoting with shell rules: ``'album:First EP'``

A term for a field the target doesn't have never matches (so ``^term`` does).
Bare terms without a field and beets' other query types are rejected with
``QueryError`` rather than approximated.

Templates support ``$field``, ``${field}``, ``$$`` and ``$path``. Unknown fields
are left as written, like beets. Item templates also see their album's fields.
Template functions (``%func{}``) raise ``TemplateError``.

ChangeSets (CHANGESET-12) follow beets semantics: album-scoped changes are
carried to the album's items for the fields in ``inherited_fields`` (default:
all album fields, as beets 2.x does); ``delete`` removes the field. Fields in
``read_only`` can't be changed, and values must fit ``field_types`` (fields not
listed there take strings only, like an untyped beets flexible attribute).
``fail_writes`` simulates tag-write failures for items, by item id.

Imports come from fixtures (``add_import_fixture``). In modes ``auto`` and
``interactive`` an album spec may carry ``_rec`` (``strong``, default, or ``weak``),
``_candidates`` (``[{"id", "distance", "fields"}]``), ``_folder`` (its album folder,
default ``<path>/<album>``) and ``_duplicate`` (asked about under ``duplicate_action:
ask``, and again when a match decision for it is applied without a duplicate answer).
Albums asked about wait in ``questions`` until ``import_decided``. Folders are
"changed" with ``change_folder``; ``add_lookup_candidate`` feeds ``lookup``.
"""

from __future__ import annotations

import hashlib
import posixpath
import re
import shlex
import sys
from collections.abc import Callable, Collection, Mapping, Sequence
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

from pydantic import JsonValue

from rifferr.artstore import ArtStore, art_problem
from rifferr.backends.base import (
    ADOPT_BATCH,
    RUN_MARKER,
    AdoptPlan,
    BackendCapabilities,
    CapabilityError,
    ChangeSetRejected,
    DecisionCallback,
    FieldKind,
    FileMoveError,
    ImportMode,
    ImportOutcome,
    ImportResult,
    QueryError,
    SharedFields,
    SkippedFolder,
    TemplateError,
)
from rifferr.backends.coerce import FALSE_WORDS, TRUE_WORDS, coerce_value
from rifferr.backends.edition_facts import album_edition_facts
from rifferr.core.artist_variants import (
    AlbumVariants,
    ArtistIndex,
    VariantMemory,
    VariantRules,
    album_rows,
    album_variants,
)
from rifferr.core.changeset import (
    ApplyResult,
    ChangeProblem,
    ChangeSet,
    FieldEffect,
    FileEffect,
    FileMode,
    QueryTerm,
    TargetRef,
    WriteFailure,
    diff_effects,
    find_conflicts,
)
from rifferr.core.covers import ART_FIELD, SHA256
from rifferr.core.editions import EditionFacts, EditionRules, LooseAlbum, LooseMatch, loose_groups
from rifferr.core.facts import DURATION_FACTS, ArtistNames, album_facts
from rifferr.core.folder_facts import FolderFact, album_folder, count
from rifferr.core.imports import (
    FolderItem,
    ImportAction,
    ImportApplyError,
    ImportCandidate,
    ImportQuestion,
    MatchThresholds,
)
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
)
from rifferr.core.moves import (
    ALL_ARTIFACTS,
    ArtifactRule,
    MovePlan,
    PathFormat,
    Tracked,
    build_plan,
    check_conflicts,
    shared_folders,
)
from rifferr.core.selection import Selection, ordered
from rifferr.core.snapshot import AlbumSnapshot, FieldValue, ItemSnapshot, label
from rifferr.tagscript.functions import BUILT_INS

DEFAULT_CAPABILITIES = BackendCapabilities(
    import_=True,
    query=True,
    templates=True,
    apply=True,
    command_env=True,
    cli=True,
    import_decisions=True,
    files=True,
    remove=True,
    art=True,
    move=True,
    adopt=True,
)
#: FakeBackend's default path format (``plan_moves``); fields as in ``render_template``.
FAKE_PATH_FORMAT = "$albumartist/$album/$track $title"
#: Suffixes a FakeBackend treats as importable music (tests only; not engine policy).
FAKE_IMPORTABLE = frozenset({".flac", ".mp3", ".ogg", ".opus", ".m4a", ".wav"})
#: Default command-line tool of a FakeBackend: prints its arguments as JSON (BACKEND-14).
ECHO_CLI = (sys.executable, "-c", "import json, sys; print(json.dumps(sys.argv[1:]))")
#: Fields a ChangeSet can't touch (as in beets: ids, paths and bookkeeping).
READ_ONLY_FIELDS = frozenset({"id", "path", "album_id", "mtime", "added"})
_INT, _FLOAT, _BOOL, _STR, _LIST = int, float, bool, str, list
#: Field types for type checks; any other field takes strings only.
DEFAULT_FIELD_TYPES: dict[str, type] = {
    **{
        f: _INT
        for f in (
            "year",
            "month",
            "day",
            "original_year",
            "original_month",
            "original_day",
            "track",
            "tracktotal",
            "disc",
            "disctotal",
            "bpm",
            "length_s",
        )
    },
    **{f: _FLOAT for f in ("rg_track_gain", "rg_album_gain", "length")},
    "comp": _BOOL,
    "genres": _LIST,
    "artists": _LIST,
    "albumartists": _LIST,
}
_EMPTY: dict[type, FieldValue] = {_INT: 0, _FLOAT: 0.0, _BOOL: False, _STR: "", _LIST: []}


@dataclass
class _Item:
    id: str
    path: str
    fields: dict[str, FieldValue]


@dataclass
class _Album:
    id: str
    path: str | None
    fields: dict[str, FieldValue]
    items: list[_Item] = field(default_factory=list[_Item])

    @property
    def artpath(self) -> str | None:
        value = self.fields.get("artpath")
        return value if isinstance(value, str) and value else None


@dataclass(frozen=True)
class ImportCall:
    path: Path
    mode: ImportMode
    run_id: str | None
    options: dict[str, str | bool] = field(default_factory=dict[str, str | bool])
    set_fields: dict[str, str] = field(default_factory=dict[str, str])


@dataclass(frozen=True)
class _Term:
    field: str
    pattern: str
    regex: bool
    negate: bool


class FakeBackend:
    def __init__(
        self,
        capabilities: BackendCapabilities | None = None,
        env: Mapping[str, str] | None = None,
        *,
        inherited_fields: frozenset[str] | None = None,
        read_only: frozenset[str] = READ_ONLY_FIELDS,
        field_types: Mapping[str, type] | None = None,
        cli: Sequence[str] = ECHO_CLI,
        art_store: Path | None = None,
        duration_fields: frozenset[str] = frozenset({"length"}),
    ) -> None:
        self.capabilities = capabilities or DEFAULT_CAPABILITIES
        self.art = ArtStore(art_store) if art_store is not None else None
        """With a store, ``ART_FIELD`` changes need the image in it (COVERS-SEARCH-18);
        without one any sha256 is accepted, as if every image were stored."""
        self.cli = list(cli)
        """argv prefix ``cli_command`` starts with; tests point it at their own script."""
        self._env = dict(env or {})
        self.inherited_fields = inherited_fields
        """Album fields carried to items on apply; ``None`` = all (beets 2.x)."""
        self.read_only = read_only
        self.field_types = dict(DEFAULT_FIELD_TYPES if field_types is None else field_types)
        self.duration_fields = duration_fields
        """Fields ``field_kinds`` calls durations, as beets' ``DurationType`` (TAG-GRID-16)."""
        self.names = ArtistNames()
        """Artist-name rules for album facts (ALBUM-FACTS-7)."""
        self.variant_rules: VariantRules | None = None
        """Artist-variant rules (ARTIST-VARIANTS-1), which tests set."""
        self.variant_memory_data = VariantMemory()
        """Remembered variant decisions (ARTIST-VARIANTS-13)."""
        self.variant_index_builds = 0
        """How often the artist index was built (ARTIST-VARIANTS-9)."""
        self._variant_index: tuple[tuple[object, ...], ArtistIndex] | None = None
        self.fact_queries: dict[str, str] = {}
        """Named item counts for album facts: name → query (ALBUM-FACTS-2)."""
        self.folder_facts: dict[str, FolderFact] = {}
        """Folder facts by name (C-FOLDER-FACTS), counted over ``folder_files``."""
        self.folder_files: dict[str, dict[str, str | None]] = {}
        """album folder -> {relative path: text}; None text can't be read (FOLDER-FACTS-3).
        ``add_album`` fills it from a spec's ``files: [{name, text}]``."""
        self.file_tags: list[str] = []
        """Fields ``file_tag_fields`` reports as written to files (FILE-TAGS-7)."""
        self.fail_writes: dict[str, str] = {}
        """item id -> error message, to simulate tag-write failures (CHANGESET-10)."""
        self.apply_calls: list[ChangeSet] = []
        self._albums: list[_Album] = []
        self._next_id = 0
        self._import_fixtures: dict[str, list[dict[str, Any]] | str] = {}
        self._imported: set[str] = set()
        self.import_calls: list[ImportCall] = []
        self._questions: dict[str, tuple[dict[str, Any], ImportQuestion]] = {}
        self._folder_versions: dict[str, int] = {}
        self._lookup_candidates: list[dict[str, Any]] = []
        self.lookup_calls: list[tuple[str, tuple[str, ...], str | None, str | None]] = []
        self.fail_lookup: str | None = None
        self.lookup_problem_text: str | None = None
        self.thresholds: MatchThresholds | None = MatchThresholds(strong=0.04, medium=0.25)
        self.plugin_problems_list: list[str] = []
        self.plugins_list: list[str] = []
        """Plugins reported by ``configured_plugins`` (LIBRARY-HUB-4, -10)."""
        self.db_initialized: bool = True
        """What ``library_stats`` reports for ``db_initialized`` (LIBRARY-HUB-1)."""
        """What ``lookup_problem`` answers (BEETS-IMPORT-19)."""
        self.music_dirs: list[Path] = []
        """What ``library_dirs`` returns."""
        self.importable_suffixes: frozenset[str] = FAKE_IMPORTABLE
        self.removed: list[tuple[str, bool]] = []
        """(album id, delete_files) per ``remove_album`` call."""
        self.deleted: list[str] = []
        """Paths ``remove_album`` would have deleted."""
        self.fs: dict[str, bytes] = {}
        """In-memory files for the ``move`` capability: absolute path -> content."""
        self.directory = "/library"
        """Destination root of ``plan_moves`` (beets: ``directory``)."""
        self.path_formats: list[PathFormat] = [PathFormat(query="default", format=FAKE_PATH_FORMAT)]
        self.fail_files: dict[str, str] = {}
        """source or destination path -> error, to make ``copy_file``/``remove_source`` fail."""
        self.same_filesystem = False
        """True: ``move`` effects rename in one step (``copy_file`` returns ``done``)."""
        self.set_paths_calls: list[list[FileEffect]] = []
        self.prune_calls: list[tuple[list[str], list[str]]] = []
        """Message ``lookup`` and ``import_decided`` fail with (network errors)."""

    # -- building ------------------------------------------------------------

    @classmethod
    def from_fixture(
        cls,
        data: Mapping[str, Any],
        capabilities: BackendCapabilities | None = None,
        env: Mapping[str, str] | None = None,
        **options: Any,
    ) -> FakeBackend:
        """``{"albums": [{<album fields>, "path"?: ..., "items": [{<item fields>}]}]}``.

        ``options`` go to the constructor (``inherited_fields``, ``read_only``, ...).
        Items get the album's inherited fields unless they set them, as in beets.
        """
        fb = cls(capabilities, env, **options)
        for album in data.get("albums", []):
            fb.add_album(album)
        return fb

    def add_album(self, spec: Mapping[str, Any]) -> AlbumSnapshot:
        fields = {k: v for k, v in spec.items() if k not in ("items", "path", "files")}
        path = (
            spec.get("path") or f"/fake/{fields.get('albumartist', '_')}/{fields.get('album', '_')}"
        )
        album = _Album(self._new_id("album"), str(path), dict(fields))
        for item_spec in spec.get("items", []):
            inherited = {k: v for k, v in fields.items() if self._inherits(k)}
            item_fields = {**inherited, **{k: v for k, v in item_spec.items() if k != "path"}}
            track = item_fields.get("track")
            name = f"{track:02d} " if isinstance(track, int) else ""
            item_path = (
                item_spec.get("path") or f"{path}/{name}{item_fields.get('title', 'track')}.flac"
            )
            album.items.append(_Item(self._new_id("item"), str(item_path), dict(item_fields)))
        folder = album_folder([i.path for i in album.items])
        if spec.get("files") and folder is not None:
            files = self.folder_files.setdefault(folder, {})
            files.update({str(f["name"]): f.get("text") for f in spec["files"]})
        self._albums.append(album)
        return _album_snapshot(album)

    def remove_album(self, album_id: str, *, delete_files: bool = False) -> list[str]:
        """Drop an album, as ``beet remove`` would (LANES-12, DASHBOARD-7). With
        ``delete_files`` the item paths are returned and recorded in ``deleted``; no
        real file is touched."""
        album = next((a for a in self._albums if a.id == album_id), None)
        if album is None:
            raise KeyError(album_id)
        self._albums = [a for a in self._albums if a.id != album_id]
        self.removed.append((album_id, delete_files))
        if not delete_files:
            return []
        paths = [item.path for item in album.items]
        self.deleted.extend(paths)
        return paths

    def add_import_fixture(
        self,
        path: Path,
        albums: Sequence[Mapping[str, Any]] | None = None,
        *,
        skip_reason: str | None = None,
    ) -> None:
        """Declare what importing ``path`` produces: albums, or a skip with a reason."""
        if skip_reason is not None:
            self._import_fixtures[str(path)] = skip_reason
        else:
            self._import_fixtures[str(path)] = [dict(a) for a in albums or []]

    def read_only_view(self) -> FakeBackend:
        """The same library, opened read-only (BACKEND-13): no apply, no import."""
        view = type(self)(
            self.capabilities.model_copy(
                update={"apply": False, "import_": False, "undo": False, "cli": False}
            ),
            self._env,
            inherited_fields=self.inherited_fields,
            read_only=self.read_only,
            field_types=self.field_types,
            duration_fields=self.duration_fields,
        )
        view._albums = self._albums
        view.plugins_list = list(self.plugins_list)
        view.db_initialized = self.db_initialized
        view.directory = self.directory
        view.path_formats = list(self.path_formats)
        view.music_dirs = list(self.music_dirs)
        return view

    def _new_id(self, kind: str) -> str:
        self._next_id += 1
        return f"{kind}-{self._next_id}"

    def _need(self, capability: str) -> None:
        if not getattr(self.capabilities, capability):
            name = BackendCapabilities.display_name(capability)
            raise CapabilityError(f"FakeBackend configured without capability '{name}'")

    # -- protocol ------------------------------------------------------------

    def session(self) -> AbstractContextManager[None]:
        """Nothing is opened per call (BEETS-IMPORT-14b)."""
        return nullcontext()

    def query(self, selection: Selection) -> list[AlbumSnapshot]:
        self._need("query")
        terms = parse_query(selection.query)
        out: list[AlbumSnapshot] = []
        ids = None if selection.ids is None else set(selection.ids)
        album_ids = None if selection.album_ids is None else set(selection.album_ids)
        excluded = set(selection.exclude_album_ids or ())
        for album in self._albums:
            if album.id in excluded:
                continue
            if selection.run_id is not None and album.fields.get(RUN_MARKER) != selection.run_id:
                continue
            if album_ids is not None and album.id not in album_ids:
                continue
            if selection.scope == "album":
                if (ids is None or album.id in ids) and _matches_all(terms, _album_env(album)):
                    out.append(_album_snapshot(album))
            else:
                items = [
                    i
                    for i in album.items
                    if (ids is None or i.id in ids) and _matches_all(terms, _item_env(i))
                ]
                if items:
                    out.append(_album_snapshot(album, items))
        if selection.order is not None:
            out = ordered(out, lambda a, f: a.fields.get(f), selection.order)
        return out[: selection.limit]

    def count(self, selection: Selection) -> int:
        return len(self.query(selection.model_copy(update={"limit": None})))

    def browse(
        self,
        selection: Selection,
        *,
        offset: int = 0,
        include_items: bool = True,
        include_art_hash: bool = True,
    ) -> tuple[list[AlbumSnapshot], int, dict[str, int]]:
        all_albums = self.query(selection.model_copy(update={"limit": None}))
        total = len(all_albums)
        end = None if selection.limit is None else offset + selection.limit
        sliced = all_albums[offset:end]
        counts = {a.id: len(a.items) for a in sliced}
        out: list[AlbumSnapshot] = []
        for album in sliced:
            fields = (
                dict(album.fields)
                if include_art_hash
                else {k: v for k, v in album.fields.items() if k != ART_FIELD}
            )
            items = album.items if (include_items or selection.scope == "item") else []
            out.append(album.model_copy(update={"fields": fields, "items": items}))
        return out, total, counts

    def album_art_info(self, album_id: str) -> tuple[str | None, str | None]:
        self._need("query")
        album = next((a for a in self._albums if a.id == album_id), None)
        if album is None:
            raise KeyError(album_id)
        sha = album.fields.get(ART_FIELD)
        path = album.fields.get("artpath")
        if isinstance(sha, str) and isinstance(path, str) and path:
            return path, sha
        return None, None

    def configured_plugins(self) -> list[str]:
        return list(self.plugins_list)

    def library_stats(self, *, recent_limit: int = 15) -> LibraryStats:
        self._need("query")
        if not self.db_initialized:
            return LibraryStats(db_initialized=False, plugins=self.configured_plugins())
        artists = {
            str(a.fields.get("albumartist") or "").strip()
            for a in self._albums
            if str(a.fields.get("albumartist") or "").strip()
        }
        items = [i for a in self._albums for i in a.items]
        total_length = 0.0
        for i in items:
            raw_len = i.fields.get("length")
            if isinstance(raw_len, int | float) and not isinstance(raw_len, bool):
                total_length += float(raw_len)
        fmt_albums: dict[str, set[str]] = {}
        fmt_items: dict[str, int] = {}
        for a in self._albums:
            for i in a.items:
                fmt = str(i.fields.get("format") or "Unknown")
                fmt_albums.setdefault(fmt, set()).add(a.id)
                fmt_items[fmt] = fmt_items.get(fmt, 0) + 1
        formats = [
            FormatCount(format=fmt, albums=len(fmt_albums[fmt]), items=count)
            for fmt, count in sorted(fmt_items.items(), key=lambda kv: (-kv[1], kv[0]))
        ]
        missing_art = sum(
            1 for a in self._albums if not (a.artpath or isinstance(a.fields.get(ART_FIELD), str))
        )
        missing_year = sum(
            1 for a in self._albums if not a.fields.get("year") or a.fields.get("year") == 0
        )
        missing_genre = sum(
            1 for a in self._albums if not (a.fields.get("genres") or a.fields.get("genre"))
        )

        def _added_of(a: _Album) -> float | None:
            raw = a.fields.get("added")
            if isinstance(raw, int | float) and not isinstance(raw, bool):
                return float(raw)
            return None

        def _year_of(a: _Album) -> int | None:
            raw = a.fields.get("year")
            if isinstance(raw, int) and not isinstance(raw, bool) and raw > 0:
                return raw
            return None

        ordered_recent = sorted(
            self._albums,
            key=lambda a: (_added_of(a) or 0.0, a.id),
            reverse=True,
        )[:recent_limit]
        recent = [
            RecentAlbum(
                id=a.id,
                albumartist=str(a.fields.get("albumartist") or ""),
                album=str(a.fields.get("album") or ""),
                year=_year_of(a),
                format=str(a.items[0].fields.get("format"))
                if a.items and a.items[0].fields.get("format")
                else None,
                added=_added_of(a),
                has_art=bool(a.artpath or isinstance(a.fields.get(ART_FIELD), str)),
                item_count=len(a.items),
            )
            for a in ordered_recent
        ]
        return LibraryStats(
            albums=len(self._albums),
            items=len(items),
            artists=len(artists),
            total_length=total_length,
            formats=formats,
            recent=recent,
            attention=LibraryAttention(
                missing_art=missing_art, missing_year=missing_year, missing_genre=missing_genre
            ),
            plugins=self.configured_plugins(),
            db_initialized=True,
        )

    def find_duplicates(
        self,
        *,
        by: DuplicateScope = "album",
        query: str = "",
        limit: int = 200,
        loose: LooseMatch | None = None,
    ) -> list[DuplicateGroup]:
        self._need("query")
        scope = "item" if by == "item" else "album"
        albums = self.query(Selection(query=query, scope=scope))
        groups: dict[str, list[DuplicateEntry]] = {}
        loose_key: dict[str, str] = {}
        if by == "loose":  # LIBRARY-EDITIONS-7
            rows = [
                LooseAlbum(
                    id=a.id,
                    albumartist=str(a.fields.get("albumartist") or ""),
                    album=str(a.fields.get("album") or ""),
                    mb_releasegroupid=str(a.fields.get("mb_releasegroupid") or "").strip(),
                )
                for a in albums
            ]
            for ids in loose_groups(rows, loose or LooseMatch()):
                loose_key |= dict.fromkeys(ids, f"loose {ids[0]}")
        if by == "item":
            for a in albums:
                for i in a.items:
                    artist = str(i.fields.get("artist") or "").strip().lower()
                    title = str(i.fields.get("title") or "").strip().lower()
                    if not artist or not title:
                        continue
                    key = f"{artist} - {title}"
                    br = i.fields.get("bitrate")
                    yr = i.fields.get("year")
                    groups.setdefault(key, []).append(
                        DuplicateEntry(
                            id=i.id,
                            album_id=a.id,
                            label=f"{i.fields.get('artist', '')} - {i.fields.get('title', '')}",
                            year=yr if isinstance(yr, int) and not isinstance(yr, bool) else None,
                            format=str(i.fields.get("format")) if i.fields.get("format") else None,
                            bitrate=br
                            if isinstance(br, int) and not isinstance(br, bool)
                            else None,
                            path=i.path,
                            item_count=1,
                        )
                    )
        else:
            for a in albums:
                if by == "loose":
                    key = loose_key.get(a.id, "")
                    if not key:
                        continue
                elif by == "mb_albumid":
                    key = str(a.fields.get("mb_albumid") or "").strip()
                    if not key:
                        continue
                else:
                    aa = str(a.fields.get("albumartist") or "").strip().lower()
                    al = str(a.fields.get("album") or "").strip().lower()
                    if not aa or not al:
                        continue
                    key = f"{aa} - {al}"
                yr = a.fields.get("year")
                first = a.items[0] if a.items else None
                br = first.fields.get("bitrate") if first else None
                groups.setdefault(key, []).append(
                    DuplicateEntry(
                        id=a.id,
                        album_id=a.id,
                        label=label(a),
                        year=yr if isinstance(yr, int) and not isinstance(yr, bool) else None,
                        format=str(first.fields.get("format"))
                        if first and first.fields.get("format")
                        else None,
                        bitrate=br if isinstance(br, int) and not isinstance(br, bool) else None,
                        path=a.path,
                        item_count=len(a.items),
                    )
                )
        out = [
            DuplicateGroup(key=k, entries=entries)
            for k, entries in sorted(groups.items())
            if len(entries) > 1
        ]
        return out[:limit]

    def preview_path_drift(self, *, query: str = "", limit: int = 200) -> PathDriftResult:
        self._need("query")
        albums = self.query(Selection(query=query, scope="album"))
        drifted: list[DriftedAlbum] = []
        truncated = False
        for album in albums:
            if not album.items:
                continue
            diff = 0
            expected_dirs: list[str] = []
            for item in album.items:
                env = {**album.fields, **item.fields}
                fmt = _pick_format(self.path_formats, env)
                rel = render_template(fmt, env)
                ext = posixpath.splitext(item.path)[1]
                dest = posixpath.normpath(posixpath.join(self.directory, rel + ext))
                if dest != item.path:
                    diff += 1
                expected_dirs.append(posixpath.dirname(dest))
            if diff > 0:
                if len(drifted) >= limit:
                    truncated = True
                    break
                cur = album.path or posixpath.dirname(album.items[0].path)
                drifted.append(
                    DriftedAlbum(
                        id=album.id,
                        label=label(album),
                        current_dir=cur,
                        expected_dir=expected_dirs[0],
                        item_count=len(album.items),
                        drifted_files=diff,
                    )
                )
        return PathDriftResult(
            checked=len(albums), drifted=len(drifted), truncated=truncated, albums=drifted
        )

    def matches(self, condition: str, target: ItemSnapshot | AlbumSnapshot) -> bool:
        self._need("query")
        terms = parse_query(condition)
        return _matches_all(terms, _snapshot_env(target, None, self._stored_fields(target)))

    def explain_query(self, query: str, album: AlbumSnapshot) -> list[QueryTerm]:
        """REVIEW-CONTEXT-2 for the fake's own subset (AND of field terms only)."""
        out: list[QueryTerm] = []
        for word in shlex.split(query):
            (term,) = parse_query(shlex.quote(word))
            out.append(
                QueryTerm(
                    term=word,
                    fields=[term.field],
                    values={term.field: cast(JsonValue, album.fields.get(term.field))},
                    matched=self.matches(shlex.quote(word), album),
                )
            )
        return out

    def escape_template(self, text: str) -> str:
        return _SPECIALS.sub(r"$\1", text)

    def evaluate(self, template: str, target: ItemSnapshot | AlbumSnapshot) -> str:
        self._need("templates")
        album_fields = self._album_fields_for(target)
        env = _snapshot_env(target, album_fields, self._stored_fields(target))
        return render_template(template, env)

    def coerce(self, field: str, value: FieldValue) -> FieldValue:
        """By ``field_types``; multi-value text splits on ``;`` (BACKEND-11)."""
        wanted = self.field_types.get(field, _STR)
        return coerce_value(wanted, value, empty=_EMPTY.get(wanted), split=_split_list)

    def album_item_fields(self) -> SharedFields:
        return SharedFields(include=self.inherited_fields, exclude=frozenset({"id", "path"}))

    def album_facts(
        self, album: AlbumSnapshot, only: Collection[str] | None = None
    ) -> dict[str, FieldValue]:
        """C-ALBUM-FACTS over the snapshot; ``fact_queries`` are the named counts. All
        facts are cheap here, so ``only`` is not needed."""
        counts = {
            name: sum(1 for item in album.items if self.matches(query, item))
            for name, query in self.fact_queries.items()
        }
        folder = album_folder([i.path for i in album.items])
        files = self.folder_files.get(folder, {}) if folder is not None else {}

        def read(rel: str) -> bytes:
            text = files[rel]
            if text is None:
                raise OSError(13, "Permission denied")
            return text.encode()

        found = count(self.folder_facts, list(files), read) if self.folder_facts else {}
        facts = album_facts(
            album.fields, [i.fields for i in album.items], self.names, counts, found
        )
        variants = self.album_variants(album)
        facts["rf_artist_variant"] = int(variants is not None and variants.any)
        return facts

    def album_fact_queries(self) -> Mapping[str, str]:
        """``fact_queries`` (CHOICE-GROUPS-12)."""
        return dict(self.fact_queries)

    def artist_names(self) -> ArtistNames:
        """``names``, which tests set (ALBUM-FACTS-7)."""
        return self.names

    def add_artist_name(self, name: str) -> str:
        if name not in self.names.names:
            self.names = ArtistNames(self.names.joiners, (*self.names.names, name))
        return f"artist names: added {name!r}"

    def remove_artist_name(self, name: str) -> str:
        wanted = name.strip().casefold()
        kept = tuple(n for n in self.names.names if n.strip().casefold() != wanted)
        self.names = ArtistNames(self.names.joiners, kept)
        return f"artist names: removed {name!r}"

    def artist_names_file(self) -> str | None:
        return "artist-names (FakeBackend)"

    def artist_variant_rules(self) -> VariantRules | None:
        return self.variant_rules

    def _artist_index(self, rules: VariantRules) -> ArtistIndex:
        """Rebuilt only when a stored artist value changed (ARTIST-VARIANTS-9)."""
        rows = [
            row
            for a in self._albums
            for row in album_rows(rules, a.id, a.fields, [i.fields for i in a.items])
        ]
        stamp = (
            id(rules),
            *sorted((r.value, r.album_id, r.mbid, r.sort, r.multi_credit) for r in rows),
        )
        if self._variant_index is None or self._variant_index[0] != stamp:
            self.variant_index_builds += 1
            self._variant_index = (stamp, ArtistIndex(rules, rows))
        return self._variant_index[1]

    def album_variants(self, album: AlbumSnapshot) -> AlbumVariants | None:
        rules = self.variant_rules
        if rules is None:
            return None
        return album_variants(
            self._artist_index(rules),
            album.id,
            album.fields,
            [i.fields for i in album.items],
            self.variant_memory_data,
        )

    def variant_memory(self) -> VariantMemory:
        return self.variant_memory_data

    def edit_variant_memory(
        self,
        *,
        different: Sequence[tuple[str, str]] = (),
        preferred: Mapping[str, str] | None = None,
        remove: bool = False,
    ) -> list[str]:
        rules = self.variant_rules
        if rules is None:
            raise ValueError("no artist variants rules (FakeBackend)")
        mem = self.variant_memory_data.model_copy(deep=True)
        lines: list[str] = []
        for a, b in different:
            same = [p for p in mem.different if mem.model_copy(update={"different": [p]})
                    .is_different(a, b, rules)]  # fmt: skip
            if remove and same:
                mem.different = [p for p in mem.different if p not in same]
                lines.append(f"forgot {a!r} / {b!r}")
            elif not remove and not same:
                mem.different.append([a, b])
                lines.append(f"remembered {a!r} / {b!r} as different artists")
        for key, spelling in (preferred or {}).items():
            current = mem.preferred.get(key)
            if remove and current is not None and (not spelling or current == spelling):
                del mem.preferred[key]
                lines.append(f"forgot the spelling {current!r} for {key!r}")
            elif not remove and current != spelling:
                mem.preferred[key] = spelling
                lines.append(f"remembered the spelling {spelling!r} for {key!r}")
        self.variant_memory_data = mem
        return lines

    def artist_variants_file(self) -> str | None:
        return "artist-variants (FakeBackend)" if self.variant_rules is not None else None

    def check(self, changes: ChangeSet) -> list[ChangeProblem]:
        self._need("query")  # read only: works on a read-only view too (TAG-GRID-7)
        problems: list[ChangeProblem] = []
        for t in changes.targets:
            if self._find(t.target) is None:
                problems.append(ChangeProblem(target=t.target, field="", message="not found"))
                continue
            for c in t.changes:
                if c.field == ART_FIELD:
                    message = self._art_problem(t.target.scope, c.op, c.new)
                else:
                    message = self._field_problem(c.field, c.op, c.new)
                if message is not None:
                    problems.append(ChangeProblem(target=t.target, field=c.field, message=message))
        return problems

    def apply(self, changes: ChangeSet) -> ApplyResult:
        self._need("apply")
        self.apply_calls.append(changes)
        problems = self.check(changes)
        if problems:
            raise ChangeSetRejected(problems)
        conflicts = find_conflicts(changes, self._current_fields)
        if conflicts:
            return ApplyResult(applied=False, conflicts=conflicts)
        touched = self._touched_albums(changes)
        before = {ref: dict(fields) for ref, fields in self._all_fields(touched)}
        for t in changes.targets:
            obj = self._find(t.target)
            assert obj is not None
            for c in t.changes:
                self._set(obj, c.field, c.new, delete=c.op == "delete")
                if c.field == ART_FIELD:
                    continue  # cover art stays on the album
                if isinstance(obj, _Album) and self._inherits(c.field):
                    for item in obj.items:
                        self._set(item, c.field, c.new, delete=c.op == "delete")
        effects: list[FieldEffect] = []
        for ref, fields in self._all_fields(touched):
            effects += diff_effects(ref, before[ref], fields)
        changed_items = {e.target.id for e in effects if e.target.scope == "item"}
        failures = [
            WriteFailure(target=TargetRef(scope="item", id=i.id), path=i.path, error=error)
            for a in touched
            for i in a.items
            if i.id in changed_items and (error := self.fail_writes.get(i.id)) is not None
        ]
        return ApplyResult(applied=True, effects=effects, write_failures=failures)

    def import_folder(
        self,
        path: Path,
        mode: ImportMode,
        decide: DecisionCallback | None,
        *,
        run_id: str | None = None,
        options: Mapping[str, str | bool] | None = None,
        set_fields: Mapping[str, str] | None = None,
        source_field: str | None = None,
        should_stop: Callable[[], bool] | None = None,
        on_decision: Callable[[ImportOutcome], None] | None = None,
    ) -> ImportResult:
        """``options`` are recorded; only ``duplicate_action: ask`` is interpreted."""
        self._need("import_")
        if mode != "quiet":
            self._need("import_decisions")
        self.import_calls.append(
            ImportCall(path, mode, run_id, dict(options or {}), dict(set_fields or {}))
        )
        report = on_decision or (lambda d: None)
        key = str(path)
        fixture = self._import_fixtures.get(key)
        reason = None
        if key in self._imported:
            reason = "already imported"
        elif fixture is None:
            reason = "no import fixture registered"
        elif isinstance(fixture, str):
            reason = fixture
        if reason is not None or not isinstance(fixture, list):
            reason = reason or "skipped"
            report(ImportOutcome(path=key, outcome="skipped", reason=reason))
            return ImportResult(skipped=[SkippedFolder(path=key, reason=reason)])
        imported: list[AlbumSnapshot] = []
        questions: list[ImportQuestion] = []
        extras: dict[str, list[str]] = {}
        ask_duplicates = (options or {}).get("duplicate_action") == "ask"
        for raw in fixture:
            if should_stop is not None and should_stop():
                break
            folder = str(raw.get("_folder") or f"{key}/{raw.get('album', 'album')}")
            duplicate = bool(raw.get("_duplicate")) and ask_duplicates
            weak = raw.get("_rec", "strong") != "strong"
            if mode != "quiet" and (duplicate or weak or mode == "interactive"):
                question = self._question(folder, raw, "duplicate" if duplicate else "match")
                self._questions[folder] = (dict(raw), question)
                questions.append(question)
                continue
            fields = _fixture_fields(raw)
            candidates = raw.get("_candidates") or []
            if mode != "quiet" and candidates:
                fields.update(candidates[0].get("fields") or {})
            album = self._add_imported(
                folder if "_folder" in raw else key,
                fields,
                run_id,
                set_fields,
                (source_field, folder) if source_field else None,
            )
            imported.append(album)
            if mode != "quiet" and candidates:  # IMPORT-EXTRAS-2: "extras" are item titles
                _note_extras(extras, album, candidates[0].get("extras"))
            report(ImportOutcome(path=album.path or key, outcome="imported"))
        self._imported.add(key)
        return ImportResult(imported=imported, questions=questions, extras=extras)

    def _add_imported(
        self,
        path: str,
        fields: Mapping[str, Any],
        run_id: str | None,
        set_fields: Mapping[str, str] | None,
        source: tuple[str, str] | None = None,
    ) -> AlbumSnapshot:
        spec = {"path": path, **fields, **(set_fields or {})}
        if source is not None:  # BEETS-IMPORT-21: (field, original folder)
            spec[source[0]] = posixpath.basename(source[1].rstrip("/"))
        if run_id is not None:
            spec[RUN_MARKER] = run_id
        return self.add_album(spec)

    def plugin_problems(self) -> list[str]:
        """``plugin_problems_list``, which tests set (BEETS-IMPORT-20)."""
        return list(self.plugin_problems_list)

    def file_tag_fields(self) -> list[str]:
        """``file_tags``, which tests set (FILE-TAGS-7)."""
        return sorted(self.file_tags)

    def field_kinds(self, fields: Sequence[str]) -> dict[str, FieldKind]:
        """Like beets: ``length`` is a duration, plus any field in ``duration_fields``
        (TAG-GRID-16)."""
        durations = self.duration_fields | DURATION_FACTS
        return {f: "duration" for f in fields if f in durations}

    def match_thresholds(self) -> MatchThresholds | None:
        """``thresholds``, which tests may change (UI-REFRESH-6)."""
        return self.thresholds

    def edition_facts(self, album: AlbumSnapshot, rules: EditionRules) -> EditionFacts:
        return album_edition_facts(album, rules, self.folder_facts)

    def folder_fact_specs(self) -> dict[str, FolderFact]:
        return dict(self.folder_facts)

    def lookup_problem(self) -> str | None:
        """``lookup_problem_text``, which tests set (BEETS-IMPORT-19)."""
        return self.lookup_problem_text

    def _fingerprint(self, folder: str) -> str:
        return f"fake:{folder}:{self._folder_versions.get(folder, 0)}"

    def change_folder(self, folder: str) -> None:
        """Simulate files changing in ``folder`` after its lookup (IMPORT-UI-11)."""
        self._folder_versions[folder] = self._folder_versions.get(folder, 0) + 1

    def add_lookup_candidate(self, spec: Mapping[str, Any]) -> None:
        """A candidate ``lookup`` finds by id or by artist/album: ``{"id", "distance",
        "fields"}``."""
        self._lookup_candidates.append(dict(spec))

    def _question(self, folder: str, raw: Mapping[str, Any], kind: str) -> ImportQuestion:
        fields = _fixture_fields(raw)
        items = [
            FolderItem(path=f"{folder}/{i.get('title', 'track')}.flac", tags=dict(i))
            for i in raw.get("items", [])
        ]
        duplicates = [
            a
            for a in (_album_snapshot(x) for x in self._albums)
            if a.fields.get("album") == fields.get("album")
        ]
        return ImportQuestion(
            kind=kind,  # type: ignore[arg-type]
            path=folder,
            fingerprint=self._fingerprint(folder),
            items=items,
            candidates=[_candidate(c) for c in raw.get("_candidates") or []],
            duplicates=duplicates if kind == "duplicate" else [],
        )

    def import_decided(
        self,
        path: Path,
        action: ImportAction,
        *,
        fingerprint: str,
        candidate_id: str | None = None,
        run_id: str | None = None,
        options: Mapping[str, str | bool] | None = None,
        set_fields: Mapping[str, str] | None = None,
        source_field: str | None = None,
    ) -> ImportResult:
        self._need("import_decisions")
        folder = str(path)
        if action == "skip":  # imports nothing, so a changed or missing folder doesn't matter
            self._questions.pop(folder, None)
            return ImportResult(skipped=[SkippedFolder(path=folder, reason="skipped by decision")])
        entry = self._questions.get(folder)
        if entry is None:
            raise ImportApplyError(f"no import question for {folder}")
        if self._fingerprint(folder) != fingerprint:
            raise ImportApplyError("the folder changed; look it up again")
        if self.fail_lookup is not None and action == "candidate":
            raise ImportApplyError(self.fail_lookup)
        raw, _ = entry
        fields = _fixture_fields(raw)
        if action == "candidate" or (candidate_id is not None and action != "asis"):
            known = [*(raw.get("_candidates") or []), *self._lookup_candidates]
            chosen = next((c for c in known if c.get("id") == candidate_id), None)
            if chosen is None:
                raise ImportApplyError(f"candidate {candidate_id} was not found again")
            fields.update(chosen.get("fields") or {})
        unanswered = (options or {}).get("duplicate_action") in (None, "ask")
        if action in ("candidate", "asis") and raw.get("_duplicate") and unanswered:
            question = self._question(folder, raw, "duplicate")  # IMPORT-UI-21
            chosen = [c for c in question.candidates if c.id == candidate_id]
            question = question.model_copy(update={"candidates": chosen})
            self._questions[folder] = (raw, question)
            return ImportResult(questions=[question])
        if action == "remove":
            for album in [a for a in self._albums if a.fields.get("album") == fields.get("album")]:
                self.remove_album(album.id)
        del self._questions[folder]
        source = (source_field, folder) if source_field else None
        album = self._add_imported(folder, fields, run_id, set_fields, source)
        extras: dict[str, list[str]] = {}
        if action == "candidate" and chosen is not None:  # IMPORT-EXTRAS-2
            _note_extras(extras, album, chosen.get("extras"))
        return ImportResult(imported=[album], extras=extras)

    def lookup(
        self,
        path: Path,
        *,
        ids: Sequence[str] = (),
        artist: str | None = None,
        album: str | None = None,
    ) -> ImportQuestion:
        self._need("import_decisions")
        folder = str(path)
        self.lookup_calls.append((folder, tuple(ids), artist, album))
        if self.fail_lookup is not None:
            raise ImportApplyError(self.fail_lookup)
        entry = self._questions.get(folder)
        if entry is None:
            raise ImportApplyError(f"no import question for {folder}")
        raw, _ = entry
        extra = [_candidate(c) for c in self._lookup_candidates]
        if ids:
            found = [c for c in extra if c.id in ids]
        elif artist or album:
            found = [
                c
                for c in extra
                if (not artist or artist.lower() in c.artist.lower())
                and (not album or album.lower() in c.album.lower())
            ]
        else:
            found = [_candidate(c) for c in raw.get("_candidates") or []]
        fresh = self._question(folder, raw, entry[1].kind)
        question = fresh.model_copy(update={"candidates": found})
        self._questions[folder] = (raw, fresh)
        return question

    def question(self, folder: str) -> ImportQuestion | None:
        entry = self._questions.get(folder)
        return entry[1] if entry else None

    def cli_command(self, subcommand: str, args: list[str], selection: Selection) -> list[str]:
        """``self.cli``, then the subcommand, args and query parts (BACKEND-14)."""
        self._need("cli")
        query = shlex.split(selection.query) if selection.query else []
        if selection.run_id is not None:
            query.insert(0, f"{RUN_MARKER}::^{re.escape(selection.run_id)}$")
        if not query:
            raise ValueError("an empty selection would run on the whole library")
        return [*self.cli, subcommand, *args, *query]

    def adopt_plan(self, path: Path, run_id: str, scratch: Path) -> AdoptPlan:
        """Each folder with importable files is one album; commands are ``self.cli``,
        ``adopt``, the run id, ``--`` and the folders (reads the folder tree on disk)."""
        self._need("adopt")
        folders = sorted({f.parent for f in path.rglob("*") if f.is_file()})
        albums = [d for d in folders if self.importable([f for f in d.iterdir() if f.is_file()])]
        known = [d for d in albums if self.library_files([f for f in d.iterdir() if f.is_file()])]
        todo = [str(d) for d in albums if d not in known]
        commands = [
            [*self.cli, "adopt", run_id, "--", *todo[i : i + ADOPT_BATCH]]
            for i in range(0, len(todo), ADOPT_BATCH)
        ]
        return AdoptPlan(commands, found=len(albums), in_library=len(known), left_out=[])

    def command_env(self) -> Mapping[str, str]:
        self._need("command_env")
        return dict(self._env)

    def library_files(self, paths: Sequence[Path]) -> set[Path]:
        self._need("files")
        known = {item.path for album in self._albums for item in album.items}
        return {p for p in paths if str(p) in known}

    def library_dirs(self) -> list[Path]:
        self._need("files")
        return list(self.music_dirs)

    def importable(self, paths: Sequence[Path]) -> set[Path]:
        self._need("files")
        return {p for p in paths if p.suffix.lower() in self.importable_suffixes}

    # -- helpers -------------------------------------------------------------

    # -- capability "move" (S-LIBRARY-MOVE) -----------------------------------------

    def add_files(self, files: Mapping[str, bytes | str]) -> None:
        """Put files in the in-memory filesystem."""
        for path, data in files.items():
            self.fs[path] = data.encode() if isinstance(data, str) else data

    def album_files(self, album_id: str) -> None:
        """Create the files of an album (items and art) with their path as content."""
        album = next(a for a in self._albums if a.id == album_id)
        for path in [i.path for i in album.items] + ([album.artpath] if album.artpath else []):
            self.fs.setdefault(path, path.encode())

    def _stat(self, path: str) -> tuple[int, str] | None:
        data = self.fs.get(path)
        return None if data is None else (len(data), hashlib.sha256(data).hexdigest())

    def _list(self, folder: str) -> list[str]:
        prefix = folder.rstrip("/") + "/"
        return [p[len(prefix) :] for p in self.fs if p.startswith(prefix)]

    def _is_dir(self, path: str) -> bool:
        prefix = path.rstrip("/") + "/"
        return any(p.startswith(prefix) for p in self.fs)

    def plan_moves(
        self,
        selection: Selection,
        *,
        mode: FileMode,
        formats: Sequence[PathFormat] | None,
        directory: Path | None,
        artifacts: Sequence[ArtifactRule] = ALL_ARTIFACTS,
        overrides: Mapping[str, FieldValue] | None = None,
    ) -> list[MovePlan]:
        self._need("move")
        root = posixpath.normpath(str(directory)) if directory is not None else self.directory
        chosen = list(formats) if formats else self.path_formats
        plans: list[MovePlan] = []
        for snap in self.query(selection.model_copy(update={"scope": "album"})):
            album = next(a for a in self._albums if a.id == snap.id)
            ref = TargetRef(scope="album", id=album.id)
            tracked: list[Tracked] = []
            for item in sorted(album.items, key=_sort_key):
                env = {**album.fields, **item.fields, **(overrides or {})}
                fmt = _pick_format(chosen, env)
                rel = render_template(fmt, env)
                ext = posixpath.splitext(item.path)[1]
                dst = posixpath.normpath(posixpath.join(root, rel + ext))
                tracked.append((TargetRef(scope="item", id=item.id), "item", item.path, dst))
            if album.artpath and tracked:
                dst_dir = posixpath.dirname(tracked[0][3])
                art_dst = posixpath.join(dst_dir, posixpath.basename(album.artpath))
                tracked.append((ref, "art", album.artpath, art_dst))
            if not tracked:
                continue
            plans.append(
                build_plan(
                    ref,
                    label(snap),
                    tracked,
                    mode=mode,
                    artifacts=artifacts,
                    list_files=self._list,
                    stat=self._stat,
                )
            )
        plans = shared_folders(plans)
        return check_conflicts(plans, root, exists=lambda p: p in self.fs, is_dir=self._is_dir)

    def _fail(self, *paths: str) -> None:
        for path in paths:
            if path in self.fail_files:
                raise FileMoveError(f"{path}: {self.fail_files[path]}")

    def copy_file(self, effect: FileEffect) -> FileEffect:
        self._need("move")
        self._fail(effect.src, effect.dst)
        if effect.dst in self.fs:
            raise FileMoveError(f"{effect.dst} already exists")
        if self._stat(effect.src) != (effect.size, effect.sha256):
            raise FileMoveError(f"{effect.src} changed since it was planned")
        if effect.mode == "move" and self.same_filesystem:
            self.fs[effect.dst] = self.fs.pop(effect.src)
            return effect.model_copy(update={"state": "done"})
        self.fs[effect.dst] = self.fs[effect.src]
        return effect.model_copy(update={"state": "copied"})

    def remove_source(self, effect: FileEffect) -> FileEffect:
        self._need("move")
        self._fail(effect.src)
        if self._stat(effect.dst) != (effect.size, effect.sha256):
            raise FileMoveError(f"{effect.dst} doesn't match; {effect.src} is kept")
        self.fs.pop(effect.src, None)
        return effect.model_copy(update={"state": "done"})

    def remove_emptied_folders(self, sources: Sequence[str], roots: Sequence[str]) -> list[str]:
        """Records the call; the fake's folders exist only through their files."""
        self._need("move")
        self.prune_calls.append((list(sources), list(roots)))
        return []

    def set_paths(self, effects: Sequence[FileEffect]) -> None:
        self._need("move")
        self.set_paths_calls.append(list(effects))
        for e in effects:
            obj = self._find(e.target)
            if e.kind == "item" and isinstance(obj, _Item):
                obj.path = e.dst
            elif e.kind == "art" and isinstance(obj, _Album):
                obj.fields["artpath"] = e.dst
        for album in self._albums:  # the album folder follows its items
            if album.items:
                album.path = posixpath.commonpath([posixpath.dirname(i.path) for i in album.items])

    def file_sha256(self, path: str) -> str | None:
        info = self._stat(path)
        return None if info is None else info[1]

    def file_stat(self, path: str) -> tuple[int, str] | None:
        return self._stat(path)

    def reconcile_file(self, effect: FileEffect) -> FileEffect:
        verified = self._stat(effect.dst) == (effect.size, effect.sha256)
        if not verified:
            return effect.model_copy(update={"state": "planned"})
        state = "copied" if effect.src in self.fs else "done"
        return effect.model_copy(update={"state": state})

    def _find(self, ref: TargetRef) -> _Album | _Item | None:
        for album in self._albums:
            if ref.scope == "album" and album.id == ref.id:
                return album
            if ref.scope == "item":
                for item in album.items:
                    if item.id == ref.id:
                        return item
        return None

    def _current_fields(self, ref: TargetRef) -> dict[str, FieldValue] | None:
        obj = self._find(ref)
        return None if obj is None else obj.fields

    def _touched_albums(self, changes: ChangeSet) -> list[_Album]:
        ids = {t.target.id for t in changes.targets}
        return [a for a in self._albums if a.id in ids or any(i.id in ids for i in a.items)]

    @staticmethod
    def _all_fields(albums: list[_Album]) -> list[tuple[TargetRef, dict[str, FieldValue]]]:
        out: list[tuple[TargetRef, dict[str, FieldValue]]] = []
        for album in albums:
            out.append((TargetRef(scope="album", id=album.id), album.fields))
            out += [(TargetRef(scope="item", id=i.id), i.fields) for i in album.items]
        return out

    def _inherits(self, name: str) -> bool:
        return self.inherited_fields is None or name in self.inherited_fields

    @staticmethod
    def _set(obj: _Album | _Item, name: str, value: FieldValue, *, delete: bool) -> None:
        if delete:
            obj.fields.pop(name, None)
        else:
            obj.fields[name] = list(value) if isinstance(value, list) else value

    def _art_problem(self, scope: str, op: str, value: FieldValue) -> str | None:
        if not self.capabilities.art:
            return "this library can't set cover art"
        if self.art is not None:
            return art_problem(scope, op, value, self.art)
        if scope != "album":
            return "cover art belongs to albums"
        if op == "set" and not (isinstance(value, str) and SHA256.fullmatch(value)):
            return "expects the image's sha256"
        return None

    def _field_problem(self, name: str, op: str, value: FieldValue) -> str | None:
        if name in self.read_only:
            return "read-only field"
        if op == "delete":
            return None
        wanted = self.field_types.get(name, _STR)
        ok = {
            _INT: isinstance(value, int) and not isinstance(value, bool),
            _FLOAT: isinstance(value, int | float) and not isinstance(value, bool),
            _BOOL: isinstance(value, bool),
            _LIST: isinstance(value, list),
        }.get(wanted, isinstance(value, str))
        return None if ok else f"expects {wanted.__name__}, got {type(value).__name__}"

    def _stored_fields(self, target: ItemSnapshot | AlbumSnapshot) -> dict[str, FieldValue]:
        scope = "album" if isinstance(target, AlbumSnapshot) else "item"
        obj = self._find(TargetRef(scope=scope, id=target.id))
        return {} if obj is None else obj.fields

    def _album_fields_for(self, target: ItemSnapshot | AlbumSnapshot) -> dict[str, FieldValue]:
        if isinstance(target, AlbumSnapshot):
            return {}
        for album in self._albums:
            if any(i.id == target.id for i in album.items):
                return album.fields
        return {}


# -- snapshots ----------------------------------------------------------------


def _sort_key(item: _Item) -> tuple[int, int]:
    def num(v: FieldValue) -> int:
        return v if isinstance(v, int) and not isinstance(v, bool) else 0

    return (num(item.fields.get("disc")), num(item.fields.get("track")))


def _fixture_fields(raw: Mapping[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in raw.items() if not k.startswith("_")}


def _candidate(spec: Mapping[str, Any]) -> ImportCandidate:
    fields = dict(spec.get("fields") or {})
    cid = str(spec["id"])
    return ImportCandidate(
        id=cid,
        source=cid.split(":", 1)[0],
        artist=str(fields.get("albumartist", fields.get("artist", ""))),
        album=str(fields.get("album", "")),
        year=fields.get("year") if isinstance(fields.get("year"), int) else None,
        tracks=int(spec.get("tracks", 0)),
        distance=float(spec.get("distance", 0.5)),
    )


def _pick_format(formats: Sequence[PathFormat], env: Mapping[str, FieldValue]) -> str:
    """First matching query wins, ``default`` last, as beets' ``paths:``."""
    for f in formats:
        if f.query != "default" and _matches_all(parse_query(f.query), env):
            return f.format
    for f in formats:
        if f.query == "default":
            return f.format
    raise TemplateError("no 'default' path format")


def _album_snapshot(album: _Album, items: list[_Item] | None = None) -> AlbumSnapshot:
    chosen = sorted(album.items if items is None else items, key=_sort_key)
    return AlbumSnapshot(
        id=album.id,
        path=album.path,
        fields=dict(album.fields),
        items=[ItemSnapshot(id=i.id, path=i.path, fields=dict(i.fields)) for i in chosen],
    )


def _album_env(album: _Album) -> dict[str, FieldValue]:
    return {**album.fields, "path": album.path}


def _item_env(item: _Item) -> dict[str, FieldValue]:
    return {**item.fields, "path": item.path}


def _snapshot_env(
    target: ItemSnapshot | AlbumSnapshot,
    album_fields: Mapping[str, FieldValue] | None,
    stored: Mapping[str, FieldValue] | None = None,
) -> dict[str, FieldValue]:
    """The target's values over its stored ones and the stored album's; ``None`` =
    absent (BACKEND-10)."""
    env = {**(album_fields or {}), **(stored or {}), **target.fields, "path": target.path}
    return {k: v for k, v in env.items() if v is not None}


def _split_list(text: str) -> list[str]:
    return [p.strip() for p in text.split(";") if p.strip()]


# -- queries ------------------------------------------------------------------

_TERM = re.compile(r"^(?P<field>[A-Za-z_][A-Za-z0-9_]*)(?P<sep>::?)(?P<pattern>.*)$", re.S)


def parse_query(query: str) -> list[_Term]:
    try:
        tokens = shlex.split(query)
    except ValueError as exc:
        raise QueryError(f"invalid query {query!r}: {exc}") from exc
    terms: list[_Term] = []
    for token in tokens:
        negate = token.startswith("^")
        body = token[1:] if negate else token
        m = _TERM.match(body)
        if m is None:
            raise QueryError(
                f"FakeBackend supports only 'field:value' and 'field::regex' terms, got {token!r}"
            )
        regex = m["sep"] == "::"
        if regex:
            try:
                re.compile(m["pattern"])
            except re.error as exc:
                raise QueryError(f"invalid regex in {token!r}: {exc}") from exc
        terms.append(_Term(m["field"], m["pattern"], regex, negate))
    return terms


def _matches_all(terms: list[_Term], env: Mapping[str, FieldValue]) -> bool:
    return all(_term_matches(t, env) != t.negate for t in terms)


def _term_matches(term: _Term, env: Mapping[str, FieldValue]) -> bool:
    value = env.get(term.field)
    if value is None:
        return False
    if term.regex:
        values = value if isinstance(value, list) else [_render(value)]
        return any(re.search(term.pattern, v) for v in values)
    if isinstance(value, bool):
        word = term.pattern.lower()
        if word in TRUE_WORDS:
            return value
        if word in FALSE_WORDS:
            return not value
        return False
    if isinstance(value, int | float):
        return _numeric_match(term, value)
    needle = term.pattern.lower()
    if isinstance(value, list):
        return any(needle in v.lower() for v in value)
    return needle in value.lower()


def _numeric_match(term: _Term, value: float) -> bool:
    try:
        if ".." in term.pattern:
            low, high = term.pattern.split("..", 1)
            return (not low or value >= float(low)) and (not high or value <= float(high))
        return value == float(term.pattern)
    except ValueError as exc:
        raise QueryError(f"{term.field}: {term.pattern!r} is not a number") from exc


# -- templates ----------------------------------------------------------------

_SPECIALS = re.compile(r"([$%},])")
"""Characters with a ``$`` escape, as in beets."""


def render_template(template: str, env: Mapping[str, FieldValue]) -> str:
    """``$field``, ``${field}``, the ``$`` escapes and Rifferr's built-in template
    functions (TEMPLATE-CONDITIONS-5); other ``%func{...}`` are a template error."""
    out, pos = _render_part(template, 0, env, stop="")
    if pos != len(template):  # pragma: no cover - _render_part reads to the end
        raise TemplateError(f"invalid template {template!r}")
    return out


_NAME = re.compile(r"[A-Za-z0-9_]+")


def _render_part(text: str, pos: int, env: Mapping[str, FieldValue], stop: str) -> tuple[str, int]:
    """Render from ``pos`` until a character in ``stop`` at this level (not consumed)."""
    out: list[str] = []
    while pos < len(text):
        c = text[pos]
        if c in stop:
            return "".join(out), pos
        if c == "$":
            nxt = text[pos + 1 : pos + 2]
            if nxt and nxt in "$%},":
                out.append(nxt)
                pos += 2
                continue
            if nxt == "{":
                end = text.find("}", pos + 2)
                name = text[pos + 2 : end] if end != -1 else ""
                if end != -1 and _NAME.fullmatch(name):
                    out.append(_render(env[name]) if name in env else text[pos : end + 1])
                    pos = end + 1
                    continue
            m = _NAME.match(text, pos + 1)
            if m:
                name = m.group(0)
                out.append(_render(env[name]) if name in env else "$" + name)
                pos = m.end()
                continue
            out.append("$")
            pos += 1
            continue
        if c == "%":
            m = _NAME.match(text, pos + 1)
            if m and text[m.end() : m.end() + 1] == "{":
                name = m.group(0)
                func = BUILT_INS.get(name)
                if func is None:
                    raise TemplateError(
                        f"FakeBackend supports only Rifferr's built-in template functions, "
                        f"not %{name}"
                    )
                args: list[str] = []
                pos = m.end() + 1
                while True:
                    arg, pos = _render_part(text, pos, env, stop=",}")
                    args.append(arg)
                    if pos >= len(text):
                        raise TemplateError(f"unclosed %{name}{{ in {text!r}")
                    pos += 1
                    if text[pos - 1] == "}":
                        break
                try:
                    out.append(str(func(*args)))
                except TypeError as exc:
                    raise TemplateError(f"%{name}: {exc}") from None
                continue
        out.append(c)
        pos += 1
    return "".join(out), pos


def _render(value: FieldValue) -> str:
    if value is None:
        return ""
    if isinstance(value, list):
        return "; ".join(value)
    return str(value)


def _note_extras(out: dict[str, list[str]], album: AlbumSnapshot, titles: object) -> None:
    """A fixture candidate's ``extras``: titles of the album's items it doesn't list."""
    if not isinstance(titles, list):
        return
    wanted = [str(t) for t in cast(list[object], titles)]
    ids = [i.id for t in wanted for i in album.items if i.fields.get("title") == t]
    if ids:
        out[album.id] = ids
