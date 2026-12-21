"""BeetsBackend: the profile's beets library, used in-process inside the worker.

The only package that may import beets (AGENTS.md, BEETS-IMPORT-1). Library
handles are opened per call and closed afterwards (BEETS-IMPORT-14).
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import shlex
import sqlite3
import sys
import threading
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from itertools import islice
from pathlib import Path
from typing import Any, cast

from beets import config as beets_config
from beets import dbcore, metadata_plugins
from beets.dbcore.query import AndQuery, InQuery, NotQuery, Query
from beets.dbcore.queryparse import parse_query_part
from beets.dbcore.types import DurationType
from beets.library import Album, Item, Library
from pydantic import JsonValue

from rifferr.artist_variant_files import edit_memory, load_memory, memory_path
from rifferr.artstore import ArtStore
from rifferr.backends import localfs
from rifferr.backends.base import (
    ADOPT_BATCH,
    RUN_MARKER,
    AdoptPlan,
    BackendCapabilities,
    CapabilityError,
    ChangeSetRejected,
    FieldKind,
    ImportMode,
    ImportOutcome,
    ImportResult,
    QueryError,
    SharedFields,
    SkippedFolder,
    TemplateError,
    run_term,
)
from rifferr.backends.beets import apply as changes_apply
from rifferr.backends.beets import art, config, file_tags, library_ops, templates
from rifferr.backends.beets import artist_variants as variant_config
from rifferr.backends.beets import facts as album_fact_config
from rifferr.backends.beets import moves as library_moves
from rifferr.backends.beets.importer import (
    AppliedImportSession,
    DecidingImportSession,
    LookupSession,
    QuietImportSession,
    add_match_extras,
    record_source,
)
from rifferr.backends.beets.queries import parse_parts, query_spans, split_words
from rifferr.backends.beets.snapshots import (
    album_snapshot,
    art_file,
    art_sha256,
    field_value,
    parse_id,
    stored_field,
)
from rifferr.backends.coerce import coerce_value
from rifferr.backends.edition_facts import album_edition_facts
from rifferr.backends.localfs import folder_fingerprint
from rifferr.beets_config import ConfigTrusted
from rifferr.core.artist_variants import AlbumVariants, VariantMemory, VariantRules, album_variants
from rifferr.core.changeset import (
    ApplyResult,
    ArtPlan,
    ChangeProblem,
    ChangeSet,
    FileEffect,
    FileMode,
    QueryTerm,
    same_value,
)
from rifferr.core.editions import EditionFacts, EditionRules, LooseMatch
from rifferr.core.facts import DURATION_FACTS, ArtistNames, album_facts
from rifferr.core.facts import PREFIX as FACT_PREFIX
from rifferr.core.folder_facts import FolderFact
from rifferr.core.ids import new_ulid
from rifferr.core.imports import ImportAction, ImportApplyError, ImportQuestion, MatchThresholds
from rifferr.core.library import DuplicateGroup, DuplicateScope, LibraryStats, PathDriftResult
from rifferr.core.moves import ALL_ARTIFACTS, ArtifactRule, MovePlan, PathFormat
from rifferr.core.profile import Profile
from rifferr.core.selection import Selection, ordered
from rifferr.core.snapshot import AlbumSnapshot, FieldValue, ItemSnapshot
from rifferr.dblocks import log_lock

CAPABILITIES = BackendCapabilities(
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

_log = logging.getLogger(__name__)


READ_ONLY_CAPABILITIES = CAPABILITIES.model_copy(
    update={
        "import_": False,
        "apply": False,
        "cli": False,
        "import_decisions": False,
        "remove": False,
        "art": False,
        "move": False,
    }
)


def from_profile(
    profile: Profile, *, read_only: bool = False, config_trusted: ConfigTrusted | None = None
) -> BeetsBackend:
    """``rifferr.backends`` entry point (BEETS-IMPORT-15, BACKEND-13)."""
    beetsdir = profile.require_beetsdir()
    config.load(beetsdir, config_trusted, profile.name)
    from rifferr.profile_store import art_store_path

    return BeetsBackend(
        Path(beetsdir).expanduser().resolve(),
        write_tags=profile.changes.write_tags,
        read_only=read_only,
        art_store=art_store_path(profile.name),
        extensions=profile.covers.extensions,
    )


#: BEETS-IMPORT-14a: seconds a library call waits for another process's SQLite lock
#: (a `beet` subprocess, the read-only worker) before failing; beets' own default is 5.
LOCK_WAIT = 30.0


class _Library(Library):
    """The profile's Library, waiting at least ``LOCK_WAIT`` for a locked database."""

    def _create_connection(self) -> Any:
        conn = super()._create_connection()
        wait = max(self.timeout, LOCK_WAIT)
        conn.execute(f"PRAGMA busy_timeout = {int(wait * 1000)}")
        return conn


class _QueryOnlyLibrary(_Library):
    """A Library whose connections refuse every write (``PRAGMA query_only``)."""

    def _create_connection(self) -> Any:
        conn = super()._create_connection()
        conn.execute("PRAGMA query_only = ON")
        return conn


_PATH_CHUNK = 500
_TEMPLATE_SPECIALS = re.compile(r"([$%},])")


def escape_template(value: str) -> str:
    """Make ``value`` literal in a beets template: ``$``, ``%``, ``}`` and ``,`` get a
    ``$`` escape (``{`` has none and needs none once ``}`` is escaped)."""
    return _TEMPLATE_SPECIALS.sub(r"$\1", value)


#: BEETS-IMPORT-19. Names beets' plugin and config key, and links beets' docs.
NO_METADATA_SOURCE = (
    "beets has no metadata source plugin loaded, so it can't find candidates for any "
    "album. Add `musicbrainz` (or another source, such as `discogs`) to `plugins:` in "
    "the beets config: https://beets.readthedocs.io/en/stable/plugins/musicbrainz.html"
)


#: BEETS-IMPORT-20. beets' bundled plugins with extra packages have Rifferr extras.
PLUGIN_NOT_LOADED = (
    "beets couldn't load the plugin `{name}` named in `plugins:`, so it runs without it. "
    "Its Python package is probably missing from Rifferr's environment: install "
    "`rifferr[plugins]` for chroma, lastgenre and discogs, or add the package with "
    "`uv run --with <package>` (see docs/getting-started.md)."
)


class BeetsBackend:
    def __init__(
        self,
        beetsdir: Path,
        *,
        write_tags: bool = True,
        read_only: bool = False,
        art_store: Path | None = None,
        extensions: Mapping[str, str] | None = None,
    ) -> None:
        if config.loaded_beetsdir() != beetsdir:
            raise RuntimeError(f"call config.load({beetsdir}) first")
        self.beetsdir = beetsdir
        self.write_tags = write_tags
        """Write changed tags to files after applying (profile ``changes.write_tags``)."""
        self.read_only = read_only
        """Opened read-only (BACKEND-13): no apply or import, and SQLite refuses writes."""
        self.extensions = extensions or {}
        self.art = ArtStore(art_store) if art_store is not None else None
        """Where cover images live by sha256 (COVERS-SEARCH-16); ``None``: no art."""
        caps = READ_ONLY_CAPABILITIES if read_only else CAPABILITIES
        self.capabilities = caps if self.art else caps.model_copy(update={"art": False})
        self._held = threading.local()
        """``lib`` and parsed ``queries`` of this thread's ``session()``, if any."""

    def _empty_readonly(self) -> bool:
        """True when opened read-only and the beets DB file does not exist or has no
        tables yet (LIBRARY-HUB-1). Raises ``QueryError`` if the parent folder is gone."""
        if not self.read_only:
            return False
        db, _ = config.library_paths()
        if not db.parent.is_dir():
            raise QueryError(f"beets library directory {db.parent} does not exist")
        return library_ops.is_uninitialized_db(db)

    @contextlib.contextmanager
    def session(self) -> Iterator[None]:
        """Keep one Library open for every call inside, in this thread (BEETS-IMPORT-14b).
        Re-entrant. Reads and writes still end their SQLite transaction, so another
        process can take the write lock at any time."""
        if getattr(self._held, "lib", None) is not None:
            yield
            return
        with self._open() as lib:
            self._held.lib = lib
            self._held.queries = {}
            try:
                yield
            finally:
                self._held.lib = self._held.queries = None

    @contextlib.contextmanager
    def library(self) -> Iterator[Library]:
        """The session's Library, or one opened for this call only (BEETS-IMPORT-14)."""
        held: Library | None = getattr(self._held, "lib", None)
        with contextlib.nullcontext(held) if held is not None else self._open() as lib:
            try:
                yield lib
            except sqlite3.OperationalError as exc:
                log_lock(config.library_paths()[0], exc)  # B-079: which process held it
                raise

    def _query(self, condition: str, model: type[Item] | type[Album]) -> Any:
        """``condition`` parsed by beets, kept for the session only: beets fixes relative
        dates (``added:-1w..``) when it parses."""
        queries: dict[tuple[type, str], Any] | None = getattr(self._held, "queries", None)
        key = (model, condition)
        if queries is not None and key in queries:
            return queries[key]
        query, _ = parse_parts(split_words(condition), model)
        if queries is not None:
            queries[key] = query
        return query

    @contextlib.contextmanager
    def _open(self) -> Iterator[Library]:
        """Open the library and close it on exit."""
        db, directory = config.library_paths()
        if not db.parent.is_dir():
            raise QueryError(f"beets library directory {db.parent} does not exist")
        try:
            lib = (_QueryOnlyLibrary if self.read_only else _Library)(str(db), str(directory))
        except sqlite3.OperationalError as exc:
            if self.read_only:
                if db.exists() and (
                    not os.access(db, os.W_OK) or not os.access(db.parent, os.W_OK)
                ):
                    raise QueryError(
                        f"beets library {db} or its folder is not writable by this user "
                        f"(check container PUID/PGID or mount permissions): {exc}"
                    ) from exc
                raise QueryError(
                    f"beets library {db} needs to be initialized or migrated by a writable "
                    f"open first (import an album or run a writable beets command): {exc}"
                ) from exc
            raise QueryError(f"can't open the beets library {db}: {exc}") from exc
        try:
            yield lib
        finally:
            lib._close()  # pyright: ignore[reportPrivateUsage]

    # -- reads -----------------------------------------------------------------

    def query(self, selection: Selection) -> list[AlbumSnapshot]:
        if self._empty_readonly():
            split_words(selection.query)  # still validate syntax on bad queries
            return []
        with self.library() as lib:
            found = islice(self._matches(lib, selection), selection.limit)
            return [album_snapshot(album, items) for album, items in found]

    def count(self, selection: Selection) -> int:
        if self._empty_readonly():
            split_words(selection.query)
            return 0
        with self.library() as lib:
            if self._is_plain_all_albums(selection):
                with lib.transaction() as tx:
                    return int(tx.query("SELECT COUNT(*) FROM albums")[0][0])
            return sum(1 for _ in self._matches(lib, selection))

    def browse(
        self,
        selection: Selection,
        *,
        offset: int = 0,
        include_items: bool = True,
        include_art_hash: bool = True,
    ) -> tuple[list[AlbumSnapshot], int, dict[str, int]]:
        """Single-open paginated read with batched item counts (LIBRARY-HUB-2)."""
        parts = split_words(selection.query)
        if self._empty_readonly():
            if parts:
                parse_parts(parts, Album if selection.scope == "album" else Item)
            return [], 0, {}
        with self.library() as lib:
            end = None if selection.limit is None else offset + selection.limit
            if self._is_plain_all_albums(selection):
                with lib.transaction() as tx:
                    total = int(tx.query("SELECT COUNT(*) FROM albums")[0][0])
                pairs = [
                    (album, None) for album in islice(_fetch(lambda: lib.albums()), offset, end)
                ]
            else:
                total = 0
                pairs: list[tuple[Album, list[Item] | None]] = []
                for idx, pair in enumerate(self._matches(lib, selection)):
                    total += 1
                    if idx >= offset and (end is None or idx < end):
                        pairs.append(pair)
            want_items = include_items or selection.scope == "item"
            album_nums = [int(a.id) for a, _ in pairs if a.id is not None]
            raw_counts = {} if want_items else library_ops.batch_item_counts(lib, album_nums)
            snaps: list[AlbumSnapshot] = []
            counts: dict[str, int] = {}
            for album, items in pairs:
                snap = album_snapshot(
                    album,
                    items,
                    include_items=want_items,
                    include_art_hash=include_art_hash,
                    include_path=selection.album_ids is not None,
                )
                snaps.append(snap)
                if want_items:
                    counts[snap.id] = len(snap.items)
                elif album.id is not None:
                    counts[snap.id] = raw_counts.get(int(album.id), 0)
                else:
                    counts[snap.id] = 0
            return snaps, total, counts

    def album_art_info(self, album_id: str) -> tuple[str | None, str | None]:
        """Look up an album's art path and SHA-256 without loading its items (LIBRARY-HUB-3)."""
        kind, number = parse_id(album_id)
        if kind != "album" or self._empty_readonly():
            raise KeyError(album_id)
        with self.library() as lib:
            album = lib.get_album(number)
            if album is None:
                raise KeyError(album_id)
            return art_file(album), art_sha256(album)

    def configured_plugins(self) -> list[str]:
        return config.plugin_names()

    def library_stats(self, *, recent_limit: int = 15) -> LibraryStats:
        if self._empty_readonly():
            return LibraryStats(db_initialized=False, plugins=self.configured_plugins())
        with self.library() as lib:
            return library_ops.library_stats(
                lib, recent_limit=recent_limit, plugins=self.configured_plugins()
            )

    def find_duplicates(
        self,
        *,
        by: DuplicateScope = "album",
        query: str = "",
        limit: int = 200,
        loose: LooseMatch | None = None,
    ) -> list[DuplicateGroup]:
        parts = split_words(query)
        if self._empty_readonly():
            if parts:
                parse_parts(parts, Item if by == "item" else Album)
            return []
        with self.library() as lib:
            return library_ops.find_duplicates(
                lib, by=by, parts=parts, limit=limit, loose=loose or LooseMatch()
            )

    def preview_path_drift(
        self,
        *,
        query: str = "",
        limit: int = 200,
        formats: Sequence[PathFormat] | None = None,
        directory: Path | None = None,
        in_library_only: bool = False,
    ) -> PathDriftResult:
        parts = split_words(query)
        if self._empty_readonly():
            if parts:
                parse_parts(parts, Album)
            return PathDriftResult()
        with self.library() as lib:
            return library_ops.preview_path_drift(
                lib,
                parts=parts,
                limit=limit,
                formats=formats,
                directory=directory,
                in_library_only=in_library_only,
            )

    @staticmethod
    def _is_plain_all_albums(selection: Selection) -> bool:
        return (
            selection.scope == "album"
            and not selection.query.strip()
            and selection.runs is None
            and selection.ids is None
            and selection.album_ids is None
            and not selection.exclude_album_ids
            and selection.order is None
        )

    def _matches(
        self, lib: Library, selection: Selection
    ) -> Iterator[tuple[Album, list[Item] | None]]:
        """The selected albums in beets' order, lazily, each with its matching items (scope
        ``item``) or ``None`` for all of them. Building snapshots is the slow part, so
        ``query`` builds them only for the albums it keeps."""
        parts = split_words(selection.query)
        allowed: set[int] | None = None
        if selection.runs is not None:
            allowed = set[int]().union(*(_run_albums(lib, r) for r in selection.runs))
        if selection.album_ids is not None:
            wanted = _album_numbers(selection.album_ids)
            allowed = wanted if allowed is None else allowed & wanted
        excluded = _album_numbers(selection.exclude_album_ids or ())
        if selection.order is not None:
            # Sorting reads only the albums' own fields, never builds snapshots.
            found = ordered(
                self._unordered(lib, selection, parts, allowed, excluded),
                lambda pair, field: stored_field(pair[0], field),
                selection.order,
            )
            yield from found
            return
        yield from self._unordered(lib, selection, parts, allowed, excluded)

    def _unordered(
        self,
        lib: Library,
        selection: Selection,
        parts: list[str],
        allowed: set[int] | None,
        excluded: set[int],
    ) -> Iterator[tuple[Album, list[Item] | None]]:
        if allowed is not None and not allowed:
            return
        if selection.scope == "album":
            if selection.ids is not None:
                albums: Iterable[Album] = _by_ids(lib, Album, selection.ids, parts)
            else:
                query, sort = _narrowed(lib, Album, parts, "id", allowed, excluded)
                albums = _fetch(lambda: lib.albums(query, sort))
            for album in albums:
                if (allowed is None or album.id in allowed) and album.id not in excluded:
                    yield album, None
            return
        by_album: dict[int, list[Item]] = {}
        if selection.ids is not None:
            items: Iterable[Item] = _by_ids(lib, Item, selection.ids, parts)
        else:
            query, sort = _narrowed(lib, Item, parts, "album_id", allowed, excluded)
            items = _fetch(lambda: lib.items(query, sort))
        for item in items:
            if (
                item.album_id is not None
                and (allowed is None or item.album_id in allowed)
                and item.album_id not in excluded
            ):
                by_album.setdefault(item.album_id, []).append(item)
        if not by_album:
            return
        # Load only the matching albums instead of scanning the entire library (LIBRARY-HUB-2).
        for aid, matched_items in by_album.items():
            album = lib.get_album(aid)
            if album is not None:
                yield album, matched_items

    def matches(self, condition: str, target: ItemSnapshot | AlbumSnapshot) -> bool:
        """On the target's values, over the stored object (BACKEND-10)."""
        with self.library() as lib:
            obj = _overlay(_load(lib, target.id), target)
            return bool(self._query(condition, type(obj)).match(obj))

    def match_spans(self, query: str, item: ItemSnapshot, field: str) -> list[tuple[int, int]]:
        """BACKEND-15 (CHOICE-SCOPE-6): parsed by beets, over the snapshot's text."""
        return query_spans(self._query(query, Item), item, field)

    def explain_query(self, query: str, album: AlbumSnapshot) -> list[QueryTerm]:
        """REVIEW-CONTEXT-2: split as beets does (shell words; a word ending in ``,``
        starts an OR alternative), each word's field from ``parse_query_part``."""
        parts = split_words(query)

        def fields_of(word: str) -> list[str]:
            if word.endswith(","):
                word = word[:-1]
            if not word:
                return []
            key = parse_query_part(word)[0]
            return [key] if key is not None else list(Album._search_fields)

        def term(text: str, words: list[str], test: str) -> QueryTerm:
            fields = list(dict.fromkeys(f for w in words for f in fields_of(w)))
            return QueryTerm(
                term=text,
                fields=fields,
                values={f: cast(JsonValue, album.fields.get(f)) for f in fields},
                matched=self.matches(test, album),
            )

        if any(p.endswith(",") for p in parts):  # an OR: one term (REVIEW-CONTEXT-3)
            return [term(query, parts, query)]
        return [term(p, [p], shlex.quote(p)) for p in parts]

    def escape_template(self, text: str) -> str:
        return escape_template(text)

    def evaluate(self, template: str, target: ItemSnapshot | AlbumSnapshot) -> str:
        """On the target's values, over the stored object (BACKEND-10)."""
        if "$" not in template and "%" not in template:
            return template  # plain text: beets' template engine returns it unchanged
        with self.library() as lib:
            obj = _overlay(_load(lib, target.id), target)
            try:
                with templates.capture() as failures:
                    out = obj.evaluate_template(template)
            except Exception as exc:  # beets raises various errors for broken templates
                raise TemplateError(f"template {template!r}: {exc}") from exc
            if failures:  # beets inlines function errors; surface them (TEMPLATE-FUNCTIONS-5)
                raise TemplateError(f"template {template!r}: {failures[0]}")
            return out

    def coerce(self, field: str, value: FieldValue) -> FieldValue:
        """By the field's beets type; flexible attributes without a type stay
        strings (BACKEND-11)."""
        model = Album if field in Album._fields and field not in Item._fields else Item
        kind: Any = model._type(field)  # pyright: ignore[reportPrivateUsage]
        wanted: Any = kind.model_type
        if wanted not in (int, float, bool, str, list):
            raise ValueError(f"field type {getattr(wanted, '__name__', wanted)} can't be set")
        empty = kind.null if kind.null is not None else None
        return coerce_value(
            wanted, value, empty=field_value(empty), split=lambda t: list(kind.parse(t))
        )

    def album_item_fields(self) -> SharedFields:
        """``Album.item_keys`` and every flexible attribute (beets' ``Album.store``)."""
        fixed = frozenset(Album._fields)  # pyright: ignore[reportPrivateUsage]
        return SharedFields(exclude=fixed - frozenset(Album.item_keys))

    def edition_facts(self, album: AlbumSnapshot, rules: EditionRules) -> EditionFacts:
        return album_edition_facts(album, rules, self.folder_fact_specs())

    def folder_fact_specs(self) -> dict[str, FolderFact]:
        return album_fact_config.folder_facts()

    def album_facts(
        self, album: AlbumSnapshot, only: Collection[str] | None = None
    ) -> dict[str, FieldValue]:
        """C-ALBUM-FACTS: built-in facts over the snapshot's (working) values, and the
        ``rifferr.album_facts`` counts as beets item queries over each working item. With
        ``only``, the counts, folder facts and variant lookup it doesn't name are skipped."""

        def asked(*names: str) -> bool:
            return only is None or any(FACT_PREFIX + n in only for n in names)

        counts = {
            name: sum(1 for item in album.items if self.matches(query, item))
            for name, query in album_fact_config.queries().items()
            if asked(name, f"share_{name}")
        }
        folder = localfs.folder_fact_counts(
            {n: f for n, f in album_fact_config.folder_facts().items() if asked(n)},
            [i.path for i in album.items],
            _log.warning,  # shortcut: worker log, not the run log; pass a run note in later
        )
        facts = album_facts(
            album.fields, [i.fields for i in album.items], self.artist_names(), counts, folder
        )
        if asked("artist_variant"):
            variants = self.album_variants(album)
            facts["rf_artist_variant"] = int(variants is not None and variants.any)
        return facts

    def album_fact_queries(self) -> Mapping[str, str]:
        """``rifferr.album_facts`` of the beets config (CHOICE-GROUPS-12)."""
        return album_fact_config.queries()

    def artist_names(self) -> ArtistNames:
        """ALBUM-FACTS-7: ``rifferr.artist_names``, re-read when the file changes."""
        return album_fact_config.load_names(album_fact_config.names_path(self.beetsdir))

    def add_artist_name(self, name: str) -> str:
        """TAGS-CHOOSE-13: append to ``rifferr.artist_names``' ``names`` (ruamel round trip)."""
        path = album_fact_config.names_path(self.beetsdir)
        if path is None:
            raise ValueError("set rifferr.artist_names in the beets config to remember names")
        return album_fact_config.add_name(path, name)

    def remove_artist_name(self, name: str) -> str:
        """ALBUM-FACTS-7a: drop from ``rifferr.artist_names``' ``names`` (ruamel round trip)."""
        path = album_fact_config.names_path(self.beetsdir)
        if path is None:
            raise ValueError("no rifferr.artist_names file is set in the beets config")
        return album_fact_config.remove_name(path, name)

    def artist_names_file(self) -> str | None:
        path = album_fact_config.names_path(self.beetsdir)
        return str(path) if path is not None else None

    # -- artist variants (F-ARTIST-VARIANTS) ------------------------------------------

    def artist_variant_rules(self) -> VariantRules | None:
        found = variant_config.rules(self.beetsdir)
        return found[1] if found is not None else None

    def _variant_memory_path(self) -> Path | None:
        found = variant_config.rules(self.beetsdir)
        return memory_path(*found) if found is not None else None

    def album_variants(self, album: AlbumSnapshot) -> AlbumVariants | None:
        """ARTIST-VARIANTS-8 against the cached library index (ARTIST-VARIANTS-9)."""
        found = variant_config.rules(self.beetsdir)
        if found is None or self._empty_readonly():
            return None
        db, _ = config.library_paths()
        index = variant_config.index(self.library, db, found[1])
        return album_variants(
            index,
            album.id,
            album.fields,
            [i.fields for i in album.items],
            load_memory(memory_path(*found)),
        )

    def variant_memory(self) -> VariantMemory:
        return load_memory(self._variant_memory_path())

    def edit_variant_memory(
        self,
        *,
        different: Sequence[tuple[str, str]] = (),
        preferred: Mapping[str, str] | None = None,
        remove: bool = False,
    ) -> list[str]:
        found = variant_config.rules(self.beetsdir)
        path = memory_path(*found) if found is not None else None
        if found is None or path is None:
            raise ValueError("set memory: in the rifferr.artist_variants rules file first")
        return edit_memory(
            path, found[1], different=different, preferred=preferred or {}, remove=remove
        )

    def artist_variants_file(self) -> str | None:
        path = self._variant_memory_path()
        return str(path) if path is not None else None

    def lookup_problem(self) -> str | None:
        """BEETS-IMPORT-19: with no metadata source plugin loaded, beets' autotagger has
        nothing to search. In beets 2.x MusicBrainz is the ``musicbrainz`` plugin, loaded
        by itself only when the config has no ``plugins:`` list."""
        # ``__wrapped__``: beets caches the answer for the process, and tests load
        # several configs in one process; a worker loads once, so both agree there.
        if metadata_plugins.find_metadata_source_plugins.__wrapped__():
            return None
        return NO_METADATA_SOURCE

    def field_kinds(self, fields: Sequence[str]) -> dict[str, FieldKind]:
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

    def file_tag_fields(self) -> list[str]:
        """FILE-TAGS-7: the ``rifferr.file_tags`` entries the beets plugin registered."""
        return sorted(file_tags.registered())

    def match_thresholds(self) -> MatchThresholds | None:
        """UI-REFRESH-6: beets' ``match.strong_rec_thresh`` and ``match.medium_rec_thresh``
        from the profile's config; ``beet import`` colors a match with them."""
        match = beets_config["match"]
        return MatchThresholds(
            strong=min(max(float(match["strong_rec_thresh"].as_number()), 0.0), 1.0),
            medium=min(max(float(match["medium_rec_thresh"].as_number()), 0.0), 1.0),
        )

    def plugin_problems(self) -> list[str]:
        """BEETS-IMPORT-20: plugins named in the config that beets couldn't load."""
        return [PLUGIN_NOT_LOADED.format(name=name) for name in config.failed_plugins()]

    def command_env(self) -> Mapping[str, str]:
        return {"BEETSDIR": str(self.beetsdir)}

    def library_files(self, paths: Sequence[Path]) -> set[Path]:
        """Items are matched by their stored path (beets keeps it as normalized bytes,
        relative to the library directory for files inside it)."""
        if not paths or self._empty_readonly():
            return set()
        wanted = {os.fsencode(os.path.normpath(os.path.abspath(p))): Path(p) for p in paths}
        found: set[Path] = set()
        with self.library() as lib:
            music = os.path.normpath(lib.directory)
            for k, v in list(wanted.items()):
                if k.startswith(music + os.sep.encode()):
                    wanted[os.path.relpath(k, music)] = v
            keys = list(wanted)
            for start in range(0, len(keys), _PATH_CHUNK):
                chunk = keys[start : start + _PATH_CHUNK]
                marks = ",".join("?" for _ in chunk)
                with lib.transaction() as tx:
                    rows = tx.query(f"SELECT path FROM items WHERE path IN ({marks})", chunk)
                for row in rows:
                    value = row[0]
                    raw = value if isinstance(value, bytes) else os.fsencode(str(value))
                    if raw in wanted:
                        found.add(wanted[raw])
            # SEC-06: stored paths aren't resolved; match the rest by real path (a linked
            # parent folder), and protect album art too.
            rest = {k: v for k, v in wanted.items() if v not in found}
            if rest:
                by_name: dict[bytes, list[Path]] = {}
                for k, v in rest.items():
                    by_name.setdefault(os.path.basename(k), []).append(v)
                with lib.transaction() as tx:
                    rows = tx.query("SELECT path FROM items UNION SELECT artpath FROM albums")
                for row in rows:
                    value = row[0]
                    if not value:
                        continue
                    raw = value if isinstance(value, bytes) else os.fsencode(str(value))
                    cands = by_name.get(os.path.basename(raw))
                    if not cands:
                        continue
                    real = os.path.realpath(os.path.join(music, raw))  # absolute raw: as is
                    for v in cands:
                        if os.fsencode(os.path.realpath(v)) == os.fsencode(real):
                            found.add(v)
        return found

    def library_dirs(self) -> list[Path]:
        _, directory = config.library_paths()
        return [directory.expanduser().resolve()]

    def importable(self, paths: Sequence[Path]) -> set[Path]:
        """As beets' importer decides (``read_item``): files ``mediafile`` recognizes as
        music, including ones that fail to read for another reason."""
        import mediafile

        out: set[Path] = set()
        for path in paths:
            try:
                mediafile.MediaFile(str(path))
            except mediafile.FileTypeError:
                continue
            except Exception:  # unreadable or damaged, but a music type: protect it
                pass
            out.add(Path(path))
        return out

    def cli_command(self, subcommand: str, args: list[str], selection: Selection) -> list[str]:
        """``python -m beets`` from this Python: the same beets and plugins (BACKEND-14).

        Each query part is one argv element, as beets reads its command line; the
        ``when`` string is split by beets' own rule first.
        """
        self._writable(f"run beet {subcommand}")
        query = split_words(selection.query) if selection.query else []
        terms: list[str] = []
        if selection.runs is not None:  # one regexp term for several runs (BATCH-STEPS-12)
            terms.append(run_term(*selection.runs))
        if selection.album_ids is not None:  # this pass's lanes only (LANES-3)
            numbers = sorted(_album_numbers(selection.album_ids))
            if not numbers:
                raise ValueError("the selection has no albums")
            # Album commands (-a) query the album's own id; item commands its album_id.
            terms.append(_ids_term("id" if _album_mode(args) else "album_id", numbers))
        # beets splits the query into OR groups at parts ending in ","; every group
        # must carry the run terms or it matches the whole library (BEETS-COMMAND-4).
        grouped: list[str] = [] if query else list(terms)
        if not query and not terms:
            raise ValueError("an empty selection would run on the whole library")
        start = True
        for part in query:
            if start:
                grouped += terms
                start = False
            grouped.append(part)
            if part.endswith(","):
                start = True
        # "--": a query part starting with "-" is a query, never a beet option.
        # -p: the same plugins as in-process, including rifferr (TEMPLATE-FUNCTIONS-3).
        plugins = ",".join(config.plugin_names())
        return [sys.executable, "-m", "beets", "-p", plugins, subcommand, *args, "--", *grouped]

    def adopt_plan(self, path: Path, run_id: str, scratch: Path) -> AdoptPlan:
        """beets' own album grouping (``albums_in_dir``), albums with a file already in
        the library left out, the rest imported by ``beet import`` with a config overlay
        that turns off everything but reading tags (BEETS-ADOPT-2 .. -4)."""
        from beets.importer.tasks import albums_in_dir

        self._writable("import")
        roots: list[str] = []
        found = known = 0
        for dirs, files in albums_in_dir(str(path)):
            paths = [Path(f) for f in files]
            if self.library_files(paths):
                found += 1
                known += 1
            elif any(self.importable([f]) for f in paths):  # stops at the first music file
                found += 1
                # A multi-disc album is its disc folders; beets groups them again from
                # their parent.
                # shortcut: a folder with loose music and album sub-folders is passed whole,
                # so beets re-reads those sub-folders too (rows replaced, files untouched);
                # pass its files alone if that turns up in real libraries.
                roots.append(dirs[0] if len(dirs) == 1 else os.path.commonpath(dirs))
        overlay = scratch / "adopt.yaml"  # JSON is YAML
        settings = {
            **{k: False for k in ("autotag", "copy", "move", "link", "hardlink", "reflink")},
            "write": False,
            "incremental": False,
            "quiet": True,
            "duplicate_action": "keep",
            "set_fields": {RUN_MARKER: escape_template(run_id)},
        }
        overlay.write_text(json.dumps({"import": settings}), encoding="utf-8")
        kept, left_out = config.adopt_plugins()
        start = [sys.executable, "-m", "beets", "-p", ",".join(kept), "-c", str(overlay)]
        commands = [
            [*start, "import", "--", *roots[i : i + ADOPT_BATCH]]
            for i in range(0, len(roots), ADOPT_BATCH)
        ]
        return AdoptPlan(commands, found=found, in_library=known, left_out=left_out)

    def check(self, changes: ChangeSet) -> list[ChangeProblem]:
        if self._empty_readonly():
            return [
                ChangeProblem(target=t.target, field="", message="not found")
                for t in changes.targets
            ]
        with self.library() as lib:
            return changes_apply.check(lib, changes, self.art)

    def _writable(self, what: str) -> None:
        if self.read_only:
            raise CapabilityError(f"this beets library is open read-only; can't {what}")

    def plan_art(self, changes: ChangeSet) -> list[ArtPlan]:
        if self.art is None:
            return []
        with self.library() as lib:
            return art.plan(lib, changes, self.art, self.extensions)

    def art_conflicts(self, plans: list[ArtPlan]) -> list[str]:
        with self.library() as lib:
            return art.conflicts(lib, plans)

    def apply(self, changes: ChangeSet, *, art_plans: list[ArtPlan] | None = None) -> ApplyResult:
        self._writable("apply changes")
        with self.library() as lib:
            problems = changes_apply.check(lib, changes, self.art)
            if problems:
                raise ChangeSetRejected(problems)
            if art_plans is None:
                art_plans = art.plan(lib, changes, self.art, self.extensions) if self.art else []
            result = changes_apply.apply(
                lib, changes, write_tags=self.write_tags, art=self.art, art_plans=art_plans
            )
        variant_config.bump(config.library_paths()[0])  # ARTIST-VARIANTS-9
        return result

    # -- capability "move" (S-LIBRARY-MOVE) ---------------------------------------

    def plan_moves(
        self,
        selection: Selection,
        *,
        mode: FileMode,
        formats: Sequence[PathFormat] | None,
        directory: Path | None,
        artifacts: Sequence[ArtifactRule] = ALL_ARTIFACTS,
        art_in_subfolders: bool = False,
        overrides: Mapping[str, FieldValue] | None = None,
    ) -> list[MovePlan]:
        self._writable("move files")
        sel = selection.model_copy(update={"scope": "album"})
        with self.library() as lib:
            albums = [a for a, _ in islice(self._matches(lib, sel), selection.limit)]
            return library_moves.plan(
                lib,
                albums,
                mode=mode,
                formats=formats,
                directory=directory,
                artifacts=artifacts,
                art_in_subfolders=art_in_subfolders,
                overrides=overrides,
            )

    def copy_file(self, effect: FileEffect) -> FileEffect:
        self._writable("move files")
        return localfs.copy_file(effect)

    def remove_source(self, effect: FileEffect) -> FileEffect:
        self._writable("move files")
        return localfs.remove_source(effect)

    def remove_emptied_folders(self, sources: Sequence[str], roots: Sequence[str]) -> list[str]:
        self._writable("move files")
        return localfs.remove_emptied_folders(list(sources), list(roots))

    def set_paths(self, effects: Sequence[FileEffect]) -> None:
        self._writable("move files")
        with self.library() as lib:
            library_moves.set_paths(lib, effects)

    file_sha256 = staticmethod(localfs.sha256)
    file_stat = staticmethod(localfs.stat_hash)

    def reconcile_file(self, effect: FileEffect) -> FileEffect:
        self._writable("move files")
        return localfs.reconcile_file(effect)

    def remove_album(self, album_id: str, *, delete_files: bool) -> list[str]:
        """beets' ``Album.remove``: with ``delete`` it deletes the files and art and
        prunes emptied folders up to the library directory."""
        self._writable("remove albums")
        kind, number = parse_id(album_id)
        if kind != "album":
            raise KeyError(album_id)
        with self.library() as lib:
            album = lib.get_album(number)
            if album is None:
                raise KeyError(album_id)
            paths = [os.fsdecode(item.path) for item in album.items()]
            album.remove(delete=delete_files, with_items=True)
        return paths if delete_files else []

    # -- import ----------------------------------------------------------------

    def import_folder(
        self,
        path: Path,
        mode: ImportMode,
        *,
        run_id: str | None = None,
        options: Mapping[str, str | bool] | None = None,
        set_fields: Mapping[str, str] | None = None,
        source_field: str | None = None,
        should_stop: Callable[[], bool] | None = None,
        on_decision: Callable[[ImportOutcome], None] | None = None,
    ) -> ImportResult:
        """Import ``path``. Quiet mode follows beets' quiet behavior; ``auto`` and
        ``interactive`` leave albums that need a person in ``questions`` (F-IMPORT-UI).
        Without ``run_id`` a fresh id still marks the albums, so the result can list them."""
        self._writable("import")
        _check_source_field(source_field)
        marker = run_id or new_ulid()
        report = on_decision or (lambda d: None)
        settings = self._import_settings(options, set_fields, marker)
        if mode != "quiet":
            settings["incremental_skip_later"] = True  # albums left for a decision come back
        with self.library() as lib, config.overlay({"import": settings}):
            before = {a.id for a in lib.albums([run_term(marker)])}
            stop = should_stop or (lambda: False)
            if mode == "quiet":
                session: QuietImportSession = QuietImportSession(
                    lib, os.fsencode(path), should_stop=stop, report=report
                )
            else:
                imp = config.beets_config()["import"]
                session = DecidingImportSession(
                    lib,
                    os.fsencode(path),
                    # IMPORT-UI-1: beets' timid option asks about every album too.
                    ask_all=mode == "interactive" or bool(imp["timid"].get(bool)),
                    ask_duplicates=imp["duplicate_action"].get(str) == "ask",
                    fingerprint=folder_fingerprint,
                    should_stop=stop,
                    report=report,
                )
            session.run()
            if source_field:
                record_source(session.tasks, source_field)
            extras = add_match_extras(lib, session)  # before the snapshots: they list them
            imported = [
                album_snapshot(a) for a in lib.albums([run_term(marker)]) if a.id not in before
            ]
        for album in imported:
            report(ImportOutcome(path=album.path or str(path), outcome="imported"))
        questions = session.questions if isinstance(session, DecidingImportSession) else []
        return ImportResult(
            imported=imported,
            skipped=[SkippedFolder(path=d.path, reason=d.reason or "") for d in session.skipped],
            duplicates=[
                SkippedFolder(path=d.path, reason=d.reason or "") for d in session.duplicates
            ],
            questions=questions,
            extras=extras,
        )

    def _import_settings(
        self,
        options: Mapping[str, str | bool] | None,
        set_fields: Mapping[str, str] | None,
        marker: str,
    ) -> dict[str, Any]:
        fields = {k: escape_template(v) for k, v in (set_fields or {}).items()}
        fields[RUN_MARKER] = escape_template(marker)
        return {
            **dict(options or {}),
            "quiet": True,
            "threaded": False,  # decisions and stop checks happen one album at a time
            "set_fields": fields,
        }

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
        """Apply an import decision to the one folder ``path`` (IMPORT-UI-11)."""
        self._writable("import")
        _check_source_field(source_field)
        if action == "skip":  # imports nothing, so a changed or missing folder doesn't matter
            return ImportResult(
                skipped=[SkippedFolder(path=str(path), reason="skipped by decision")]
            )
        if not path.is_dir() or folder_fingerprint(str(path)) != fingerprint:
            raise ImportApplyError("the folder changed; look it up again")
        if action == "candidate" and not candidate_id:
            raise ImportApplyError("choose a candidate")
        marker = run_id or new_ulid()
        settings = self._import_settings(options, set_fields, marker)
        settings["incremental"] = False  # the lookup left this folder for now, on purpose
        settings["autotag"] = candidate_id is not None
        if candidate_id is not None:
            settings["search_ids"] = [candidate_id.split(":", 1)[-1]]
        # A person is deciding, so an unanswered duplicate becomes a question (IMPORT-UI-21).
        settings["duplicate_action"] = (
            action
            if action in ("keep", "remove", "merge")
            else dict(options or {}).get("duplicate_action") or "ask"
        )
        with self.library() as lib, config.overlay({"import": settings}):
            before = {a.id for a in lib.albums([run_term(marker)])}
            session = AppliedImportSession(
                lib,
                os.fsencode(path),
                candidate_id=candidate_id,
                fingerprint=fingerprint,
                should_stop=lambda: False,
                report=lambda d: None,
            )
            session.run()
            if source_field:
                record_source(session.tasks, source_field)
            extras = add_match_extras(lib, session)  # before the snapshots: they list them
            imported = [
                album_snapshot(a) for a in lib.albums([run_term(marker)]) if a.id not in before
            ]
        if session.missing is not None:
            raise ImportApplyError(session.missing)
        if session.question is not None and not imported:
            return ImportResult(questions=[session.question])
        if not imported:
            reasons = "; ".join(d.reason or "" for d in session.skipped) or "nothing was imported"
            raise ImportApplyError(reasons)
        return ImportResult(imported=imported, extras=extras)

    def lookup(
        self,
        path: Path,
        *,
        ids: Sequence[str] = (),
        artist: str | None = None,
        album: str | None = None,
    ) -> ImportQuestion:
        """Look ``path`` up again without importing (IMPORT-UI-9)."""
        if not path.is_dir():
            raise ImportApplyError(f"{path} is not a folder any more")
        settings = {"quiet": True, "threaded": False, "autotag": True, "incremental": False}
        with self.library() as lib, config.overlay({"import": settings}):
            session = LookupSession(
                lib, os.fsencode(path), ids=list(ids), artist=artist, album=album
            )
            session.run()
        return ImportQuestion(
            kind="match",
            path=str(path),
            fingerprint=folder_fingerprint(str(path)),
            items=session.items,
            candidates=session.found,
        )


# -- helpers ------------------------------------------------------------------


def _album_mode(args: list[str]) -> bool:
    """``-a``/``--album``, also inside a short-flag cluster such as ``-ay``."""
    for arg in args:
        if arg == "--":
            break
        if arg == "--album" or (re.fullmatch(r"-[A-Za-z]+", arg) and "a" in arg):
            return True
    return False


def _check_source_field(field: str | None) -> None:
    """BEETS-IMPORT-21: the source folder goes in a flexible attribute, never a beets field."""
    fixed = {*Album._fields, *Item._fields}  # pyright: ignore[reportPrivateUsage]
    if field is not None and field in fixed:
        raise ImportApplyError(f"source_field {field!r} is a beets field; use a new name")


def _run_albums(lib: Library, run_id: str) -> set[int]:
    """Ids of the albums carrying this run's marker, read in SQL: beets matches a query on a
    flexible attribute in Python, loading every album. Same albums as ``run_term``."""
    table = Album._flex_table  # pyright: ignore[reportPrivateUsage]
    with lib.transaction() as tx:
        rows = tx.query(
            f"SELECT entity_id FROM {table} WHERE key = ? AND value = ?", (RUN_MARKER, run_id)
        )
    return {int(row[0]) for row in rows}


def _ids_term(field: str, numbers: list[int]) -> str:
    """One regexp query term matching exactly these ids (beets compares the text)."""
    return f"{field}::^({'|'.join(str(n) for n in numbers)})$"


# SQLite binds at most 32766 values per statement; larger id sets are filtered in Python.
_MAX_SQL_IDS = 10_000


def _narrowed(
    lib: Library,
    model: type[Item] | type[Album],
    parts: list[str],
    field: str,
    allowed: set[int] | None,
    excluded: set[int],
) -> tuple[Any, Any]:
    """``parts`` with the album id limits added as SQL ``IN`` terms on ``field``, and the
    query's own sort (``None``: beets' default). The caller still filters by the limits,
    so an id set too large for one statement is only left out of the SQL."""
    limits: list[Query] = []
    if allowed is not None and len(allowed) <= _MAX_SQL_IDS:
        limits.append(InQuery(field, sorted(allowed)))
    if excluded and len(excluded) <= _MAX_SQL_IDS:
        limits.append(NotQuery(InQuery(field, sorted(excluded))))
    if not limits:
        return parts, None  # beets parses the words itself, as before
    with lib.music_dir_context():
        query, sort = parse_parts(parts, model)
    return AndQuery([query, *limits]), sort or None


def _album_numbers(ids: tuple[str, ...]) -> set[int]:
    """beets album ids for the album snapshot ids in ``ids`` (``Selection.album_ids``)."""
    numbers: set[int] = set()
    for raw in ids:
        try:
            kind, number = parse_id(raw)
        except KeyError:
            continue
        if kind == "album":
            numbers.add(number)
    return numbers


def _by_ids[M: (Item, Album)](
    lib: Library, model: type[M], ids: tuple[str, ...], parts: list[str]
) -> list[M]:
    """The albums or items with these snapshot ids (``Selection.ids``) that match
    ``parts``; ids of the other kind, or that no longer exist, are skipped."""
    query, _ = parse_parts(parts, model)
    kind = "album" if model is Album else "item"
    get = lib.get_album if model is Album else lib.get_item
    found: list[M] = []
    for raw in dict.fromkeys(ids):
        try:
            id_kind, number = parse_id(raw)
        except KeyError:
            continue
        if id_kind != kind:
            continue
        obj = get(number)
        if obj is not None and query.match(obj):
            found.append(cast(M, obj))
    return found


def _fetch[T](fetch: Callable[[], T]) -> T:
    try:
        return fetch()
    except dbcore.InvalidQueryError as exc:
        raise QueryError(str(exc)) from exc


def _overlay(obj: Item | Album, target: ItemSnapshot | AlbumSnapshot) -> Item | Album:
    """``obj`` with the snapshot's values, in memory only (never stored).
    ``None`` removes a flexible attribute (BACKEND-10)."""
    fixed = type(obj)._fields  # pyright: ignore[reportPrivateUsage]
    for key, value in target.fields.items():
        if key in ("id", "path"):
            continue
        if value is None and key not in fixed:
            with contextlib.suppress(KeyError):  # an album field an item only inherits
                del obj[key]
        elif not same_value(field_value(obj.get(key)), value):
            obj[key] = value
    return obj


def _load(lib: Library, snapshot_id: str) -> Item | Album:
    kind, number = parse_id(snapshot_id)
    obj = lib.get_album(number) if kind == "album" else lib.get_item(number)
    if obj is None:
        raise KeyError(f"{snapshot_id} is no longer in the library")
    return obj


__all__ = ["BeetsBackend", "escape_template", "from_profile"]
