"""LibraryBackend protocol and capabilities (C-BACKEND). Plugins use rifferr.backends."""

from __future__ import annotations

import re
from collections.abc import Callable, Collection, Mapping, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Literal, Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field

from rifferr.core.artist_variants import AlbumVariants, VariantMemory, VariantRules
from rifferr.core.changeset import (
    ApplyResult,
    ChangeProblem,
    ChangeSet,
    FileEffect,
    FileMode,
    QueryTerm,
)
from rifferr.core.editions import EditionFacts, EditionRules, LooseMatch
from rifferr.core.facts import ArtistNames
from rifferr.core.folder_facts import FolderFact
from rifferr.core.imports import ImportAction, ImportQuestion, MatchThresholds
from rifferr.core.library import (
    DuplicateGroup,
    DuplicateScope,
    InputKind,
    LibraryStats,
    PathDriftResult,
    ValueQuery,
)
from rifferr.core.moves import ArtifactRule, MovePlan, PathFormat
from rifferr.core.selection import Selection
from rifferr.core.snapshot import AlbumSnapshot, FieldValue, ItemSnapshot

#: Flexible attribute holding the id of the run that imported or last touched an album.
RUN_MARKER: Final = "rifferr_run"


def run_term(*run_ids: str) -> str:
    """A beets regexp query term for the albums carrying any of these runs' markers."""
    runs = "|".join(re.escape(r) for r in run_ids)
    return f"{RUN_MARKER}::^{runs if len(run_ids) == 1 else f'({runs})'}$"


ImportMode = Literal["quiet", "auto", "interactive"]

FieldKind = Literal["duration"]
"""How a field's value is shown, from the backend's own field types (F-TAG-GRID TAG-GRID-16):
``duration`` holds seconds and is shown as ``m:ss``."""


class CapabilityError(RuntimeError):
    """A method was called that this backend doesn't support (BACKEND-2)."""


class QueryError(ValueError):
    """A condition or query string is invalid for this backend."""


class TemplateError(ValueError):
    """A template is invalid or uses something this backend doesn't support."""


class FileMoveError(RuntimeError):
    """One file of a FileChangeSet couldn't be copied, verified or removed (LIBRARY-MOVE-10)."""


class ChangeSetRejected(ValueError):
    """``apply`` was given changes that ``check`` refuses (CHANGESET-2). Nothing was applied."""

    def __init__(self, problems: list[ChangeProblem]) -> None:
        self.problems = problems
        super().__init__("; ".join(f"{p.target.label()} {p.field}: {p.message}" for p in problems))


#: Most album folders one adopt command gets (S-BEETS-ADOPT BEETS-ADOPT-5).
ADOPT_BATCH = 100


@dataclass(frozen=True)
class AdoptPlan:
    """How to add a folder's albums to the library as they are (S-BEETS-ADOPT)."""

    commands: list[list[str]]
    """One argv per batch of at most ``ADOPT_BATCH`` album folders."""
    found: int
    """Albums with music in the folder."""
    in_library: int
    """Of those, albums with a music file already in the library (left out)."""
    left_out: list[str]
    """Plugins the commands don't load (BEETS-ADOPT-4)."""


@dataclass(frozen=True)
class SharedFields:
    """Album fields a backend copies to the album's items when the album is stored
    (BACKEND-12, TAGSCRIPT-3). ``include=None`` means every field not in ``exclude``
    (beets: fixed ``Album.item_keys`` and all flexible attributes)."""

    include: frozenset[str] | None = None
    exclude: frozenset[str] = frozenset()

    def __contains__(self, field: object) -> bool:
        if not isinstance(field, str) or field in self.exclude:
            return False
        return self.include is None or field in self.include


class BackendCapabilities(BaseModel):
    """What a library backend can do (BACKEND-2).

    Step types declare the capabilities they need with the same model: a field
    set to ``True`` means "required".
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    import_: bool = False
    query: bool = False
    templates: bool = False
    apply: bool = False
    undo: bool = False
    command_env: bool = False
    cli: bool = False
    """The backend has a command-line tool steps can run (BACKEND-14)."""
    import_decisions: bool = False
    """``import_folder`` can ask about albums (modes ``auto``/``interactive``), and
    ``import_decided``/``lookup`` answer them (F-IMPORT-UI)."""
    files: bool = False
    """``library_files``, ``library_dirs`` and ``importable`` answer which files and
    folders the library owns or could import (S-FILES-CLEANUP FILES-CLEANUP-12, -17)."""
    remove: bool = False
    """``remove_album`` removes an album from the library (F-DASHBOARD DASHBOARD-7)."""
    art: bool = False
    """Albums carry ``art_sha256`` (``core.covers.ART_FIELD``), and ``apply`` sets or removes
    an album's cover when a ChangeSet changes it (S-COVERS-SEARCH COVERS-SEARCH-16). The
    image must be in the profile's art store; the old art is copied there first."""
    adopt: bool = False
    """``adopt_plan`` adds a folder's albums to the library as they are (S-BEETS-ADOPT)."""
    move: bool = False
    """``plan_moves``, ``copy_file``, ``remove_source``, ``set_paths``, ``file_sha256``,
    ``file_stat`` and ``reconcile_file`` move or copy an album's files (S-LIBRARY-MOVE)."""

    @staticmethod
    def display_name(field: str) -> str:
        return field.rstrip("_")

    def missing(self, required: BackendCapabilities) -> list[str]:
        """Display names of capabilities ``required`` asks for that ``self`` lacks."""
        return [
            self.display_name(name)
            for name in type(self).model_fields
            if getattr(required, name) and not getattr(self, name)
        ]


class SkippedFolder(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    path: str
    reason: str


class ImportOutcome(BaseModel):
    """One album decision, reported while an import runs."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    path: str
    outcome: Literal["imported", "skipped", "duplicate"]
    reason: str | None = None


class ImportResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    imported: list[AlbumSnapshot] = Field(default_factory=list[AlbumSnapshot])
    skipped: list[SkippedFolder] = Field(default_factory=list[SkippedFolder])
    duplicates: list[SkippedFolder] = Field(
        default_factory=list[SkippedFolder],
        description="Albums that matched one already in the library; reason = what was done. "
        "A duplicate that was kept is also in imported, one that was skipped also in skipped.",
    )
    questions: list[ImportQuestion] = Field(
        default_factory=list[ImportQuestion],
        description="Albums left in place for an import decision (F-IMPORT-UI IMPORT-UI-4)",
    )
    extras: dict[str, list[str]] = Field(
        default_factory=dict[str, list[str]],
        description="Imported album id -> its files the matched release doesn't list, as "
        "item ids in the backend's order (F-IMPORT-EXTRAS IMPORT-EXTRAS-2)",
    )


@runtime_checkable
class MatchSpans(Protocol):
    """Optional backend method (C-BACKEND amendment, F-CHOICE-SCOPE CHOICE-SCOPE-6)."""

    def match_spans(self, query: str, item: ItemSnapshot, field: str) -> list[tuple[int, int]]:
        """``[start, end)`` ranges of ``field``'s value in ``item`` that ``query``'s regex
        (``field::re``) and substring (``field:text``) terms on that field matched, merged.
        OR alternatives all count; negated and other terms give none. Reads only the
        snapshot: no templates, no files."""
        ...


def match_spans(
    backend: object, query: str, item: ItemSnapshot, field: str
) -> list[tuple[int, int]]:
    """``backend.match_spans`` when the backend has it, else ``[]`` (no highlight)."""
    if isinstance(backend, MatchSpans):
        return backend.match_spans(query, item, field)
    return []


@runtime_checkable
class LibraryBackend(Protocol):
    """The engine's only view of a music library (architecture §8, BACKEND-1).

    Condition and template syntax belong to the backend: beets query and
    template syntax under BeetsBackend.
    """

    capabilities: BackendCapabilities

    def session(self) -> AbstractContextManager[None]:
        """Calls inside share one open library handle, for one step run, preview or move plan
        (S-BEETS-IMPORT BEETS-IMPORT-14b). Re-entrant; a no-op where nothing is opened per call."""
        ...

    def query(self, selection: Selection) -> list[AlbumSnapshot]: ...

    def count(self, selection: Selection) -> int:
        """Count all matching albums without building snapshots or applying the limit."""
        ...

    def browse(
        self,
        selection: Selection,
        *,
        offset: int = 0,
        include_items: bool = True,
        include_art_hash: bool = True,
    ) -> tuple[list[AlbumSnapshot], int, dict[str, int]]:
        """Page of albums matching ``selection``, total matched album count, and track
        counts per returned album id — in a single library open (LIBRARY-HUB-2)."""
        ...

    def album_art_info(self, album_id: str) -> tuple[str | None, str | None]:
        """An album's art file path and SHA-256 without loading its items (LIBRARY-HUB-3).
        Raises ``KeyError`` if the album does not exist."""
        ...

    def matching_fields(self, selection: Selection) -> dict[str, InputKind]: ...

    # None means the field is neither text nor a list (FIELD-SUGGEST-2).
    def field_values(self, query: ValueQuery) -> list[str] | None: ...

    def library_stats(self, *, recent_limit: int = 15) -> LibraryStats:
        """Fast library overview stats without disk I/O (LIBRARY-HUB-4)."""
        ...

    def find_duplicates(
        self,
        *,
        by: DuplicateScope = "album",
        query: str = "",
        limit: int = 200,
        loose: LooseMatch | None = None,
    ) -> list[DuplicateGroup]:
        """Duplicate groups in the library, read-only (LIBRARY-HUB-5). ``by="loose"``:
        albums grouped by ``rifferr.core.editions.loose_groups`` with ``loose`` (default
        settings when None; S-LIBRARY-EDITIONS LIBRARY-EDITIONS-7)."""
        ...

    def preview_path_drift(
        self,
        *,
        query: str = "",
        limit: int = 200,
        formats: Sequence[PathFormat] | None = None,
        directory: Path | None = None,
        in_library_only: bool = False,
    ) -> PathDriftResult:
        """Albums whose current item paths differ from configured destinations (LIBRARY-HUB-6).
        ``formats`` / ``directory`` replace the backend's own, as in ``plan_moves``; with
        ``in_library_only``, albums outside ``directory`` (or the library's folder) are
        listed in ``outside`` instead (LIBRARY-HUB-24)."""
        ...

    def configured_plugins(self) -> list[str]:
        """Backend plugins loaded for this profile (LIBRARY-HUB-4, -10)."""
        ...

    def evaluate(self, template: str, target: ItemSnapshot | AlbumSnapshot) -> str: ...

    def escape_template(self, text: str) -> str:
        """``text`` made literal in a template: ``evaluate`` of the result gives back
        ``text`` on any target (SEC-22)."""
        ...

    def matches(self, condition: str, target: ItemSnapshot | AlbumSnapshot) -> bool: ...

    def explain_query(self, query: str, album: AlbumSnapshot) -> list[QueryTerm]:
        """``query`` split by the backend's own parser into its terms, each tested on
        ``album``'s values (REVIEW-CONTEXT-2, -3); an OR query is one term. Reads only;
        raises ``QueryError`` for a query it can't parse."""
        ...

    # ``evaluate`` and ``matches`` use the field values in ``target``, not the stored
    # ones; fields absent from it fall back to the stored object, and a field given
    # as ``None`` counts as absent (BACKEND-10).

    def coerce(self, field: str, value: FieldValue) -> FieldValue:
        """``value`` converted to ``field``'s type (BACKEND-11). Strings are parsed;
        ``''`` is the type's empty value. Lists pass through unchanged (``check``
        rejects them for single-value fields). Raises ``ValueError`` if it can't."""
        ...

    def album_item_fields(self) -> SharedFields:
        """Album fields carried to the album's items on store (BACKEND-12)."""
        ...

    def album_facts(
        self, album: AlbumSnapshot, only: Collection[str] | None = None
    ) -> dict[str, FieldValue]:
        """Computed facts of ``album`` from its (working) values (C-ALBUM-FACTS): the built-in ones
        and the backend's named item counts, all integers. With ``only`` (fact names,
        ``core.facts.referenced``) a backend may leave out costly facts not in it."""
        ...

    def album_fact_queries(self) -> Mapping[str, str]:
        """The named item counts of ALBUM-FACTS-2: fact name (without ``rf_``) → the item
        query it counts. Read-only (F-CHOICE-GROUPS CHOICE-GROUPS-12)."""
        ...

    def artist_names(self) -> ArtistNames:
        """The artist-name rules facts use (ALBUM-FACTS-7); empty when none are set."""
        ...

    def add_artist_name(self, name: str) -> str:
        """Add ``name`` to the artist-name rules' ``names`` (S-TAGS-CHOOSE TAGS-CHOOSE-13),
        so later albums with it aren't flagged. Returns a line saying what changed; raises
        ``ValueError`` when the backend has no rules file to write."""
        ...

    def remove_artist_name(self, name: str) -> str:
        """Remove ``name`` from the artist-name rules' ``names``, ignoring case and outer
        spaces (ALBUM-FACTS-7a). Changes no album. Returns a line saying what changed;
        raises ``ValueError`` when the backend has no rules file to write."""
        ...

    def artist_names_file(self) -> str | None:
        """Where the artist-name rules live, for display; None when none are set
        (ALBUM-FACTS-7a)."""
        ...

    def artist_variant_rules(self) -> VariantRules | None:
        """The artist-variant rules (F-ARTIST-VARIANTS ARTIST-VARIANTS-1); None when none
        are set. Raises ``ValueError`` for a rules file that can't be used."""
        ...

    def album_variants(self, album: AlbumSnapshot) -> AlbumVariants | None:
        """Other spellings of ``album``'s artist values, in the library (other albums) and on
        the album itself, from its working values (ARTIST-VARIANTS-5 .. -8); remembered
        different pairs left out. None when no rules are set. Reads the library only when
        its cached index is stale (ARTIST-VARIANTS-9)."""
        ...

    def variant_memory(self) -> VariantMemory:
        """The remembered variant decisions (ARTIST-VARIANTS-13); empty with no memory file."""
        ...

    def edit_variant_memory(
        self,
        *,
        different: Sequence[tuple[str, str]] = (),
        preferred: Mapping[str, str] | None = None,
        remove: bool = False,
    ) -> list[str]:
        """Remember (or, with ``remove``, forget) different pairs and preferred spellings (ARTIST-
        VARIANTS-13, -15). Returns lines saying what changed; raises ``ValueError`` when no memory
        file is set."""
        ...

    def artist_variants_file(self) -> str | None:
        """The memory file, for display; None when none is set (ARTIST-VARIANTS-15)."""
        ...

    def check(self, changes: ChangeSet) -> list[ChangeProblem]:
        """Problems that stop ``changes`` from being applied: unknown targets, read-only
        fields, values the field can't store (CHANGESET-2). Empty when it can apply."""
        ...

    def apply(self, changes: ChangeSet) -> ApplyResult:
        """Apply all of ``changes`` or nothing (CHANGESET-8).

        Every field's ``old`` is compared with its current value first; on any
        difference nothing is written and the conflicts are returned. Raises
        ``ChangeSetRejected`` if ``check`` finds problems. Only the engine calls this,
        after journaling the intent (CHANGESET-13, JOURNAL-1).
        """
        ...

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
        """Import ``path``; imported albums get ``RUN_MARKER = run_id`` when given.

        ``options`` override backend importer settings for this import only.
        ``set_fields`` are stored on every imported album and its items (plain strings).
        ``source_field`` names a flexible attribute that gets each imported album's original
        folder name (BEETS-IMPORT-21); also for ``import_decided``.
        ``should_stop`` is polled between albums; when it returns True the import stops
        early and returns what was done so far. ``on_decision`` may be called from
        another thread.
        """
        ...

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
        """Import the one album folder ``path`` as decided (IMPORT-UI-11).

        ``candidate`` applies the candidate with ``candidate_id`` (looked up again by its
        id), ``asis`` keeps the current tags, ``skip`` imports nothing, and ``keep`` /
        ``remove`` / ``merge`` answer a duplicate. Raises ``ImportApplyError`` when the
        folder no longer has ``fingerprint``, or the candidate isn't found again.
        """
        ...

    def lookup(
        self,
        path: Path,
        *,
        ids: Sequence[str] = (),
        artist: str | None = None,
        album: str | None = None,
    ) -> ImportQuestion:
        """Look album folder ``path`` up again (IMPORT-UI-9): its current fingerprint and
        items, and candidates by ``ids``, by ``artist``/``album``, or from a plain lookup
        when neither is given. Raises ``ImportApplyError`` when it can't."""
        ...

    def edition_facts(self, album: AlbumSnapshot, rules: EditionRules) -> EditionFacts:
        """One library album as a copy for edition compare, read-only and bounded
        (F-EDITION-COMPARE EDITION-COMPARE-4)."""
        ...

    def folder_fact_specs(self) -> Mapping[str, FolderFact]:
        """The profile's folder facts by name (C-FOLDER-FACTS), for counting them in a
        folder that isn't in the library yet (F-EDITION-COMPARE ``fact:``)."""
        ...

    def lookup_problem(self) -> str | None:
        """Why album lookups can't find any candidates, whatever the folder (beets: no
        metadata source plugin is loaded), or ``None`` (BEETS-IMPORT-19)."""
        ...

    def field_kinds(self, fields: Sequence[str]) -> dict[str, FieldKind]:
        """The display kind of each of ``fields`` that has one, from the backend's field
        types, never from a list of names (TAG-GRID-16). Fields without one are left out."""
        ...

    def file_tag_fields(self) -> list[str]:
        """Flexible attributes the backend also writes into the files as tags, sorted
        (C-FILE-TAGS FILE-TAGS-7); empty when none are mapped."""
        ...

    def match_thresholds(self) -> MatchThresholds | None:
        """The distances up to which the backend calls a candidate a strong or a medium
        match, or ``None`` when it has no such notion (F-UI-REFRESH UI-REFRESH-6)."""
        ...

    def plugin_problems(self) -> list[str]:
        """One message per plugin the backend's config asks for but couldn't load
        (BEETS-IMPORT-20); empty when all loaded."""
        ...

    def command_env(self) -> Mapping[str, str]:
        """Environment for CLI subprocess steps (e.g. ``BEETSDIR``)."""
        ...

    def library_files(self, paths: Sequence[Path]) -> set[Path]:
        """Which of ``paths`` (absolute files) are items in the library (``files``)."""
        ...

    def library_dirs(self) -> list[Path]:
        """Folders the library keeps its music in (beets: ``directory``) (``files``)."""
        ...

    def albums_in(self, folder: str) -> list[str]:
        """Ids of albums with an item file inside ``folder`` (``move``, EDITION-RENAMES-9)."""
        ...

    def importable(self, paths: Sequence[Path]) -> set[Path]:
        """Which of ``paths`` the backend could import as music (``files``): for beets,
        files its tag library recognizes, even when they fail to read."""
        ...

    def remove_album(self, album_id: str, *, delete_files: bool) -> list[str]:
        """Remove the album and its items from the library (``remove``, DASHBOARD-7).

        With ``delete_files`` its files are deleted too, and folders left empty inside
        the library folders are removed; returns the deleted files' paths. Raises
        ``KeyError`` for an unknown album. Only the worker's import undo calls this,
        after journaling the removal (DASHBOARD-8).
        """
        ...

    def cli_command(self, subcommand: str, args: list[str], selection: Selection) -> list[str]:
        """The argv that runs ``subcommand`` of the backend's command-line tool on ``selection``
        (BACKEND-14): the tool, ``subcommand``, ``args``, then the selection as query arguments,
        last. Raises ``ValueError`` for a selection that would match the whole library."""
        ...

    def adopt_plan(self, path: Path, run_id: str, scratch: Path) -> AdoptPlan:
        """The commands that add the albums in ``path`` that aren't in the library yet,
        as they are, marked with ``run_id`` (``adopt``, BEETS-ADOPT-2 .. -4). Files the
        commands need go in ``scratch``, an empty folder the caller removes."""
        ...

    # -- capability "move" (S-LIBRARY-MOVE) ------------------------------------------
    # Only the engine calls the writing methods, after journaling (LIBRARY-MOVE-7).

    def plan_moves(
        self,
        selection: Selection,
        *,
        mode: FileMode,
        formats: Sequence[PathFormat] | None,
        directory: Path | None,
        artifacts: Sequence[ArtifactRule],
        art_in_subfolders: bool = False,
        overrides: Mapping[str, FieldValue] | None = None,
    ) -> list[MovePlan]:
        """One plan per selected album: its items, art file and matching artifacts with
        their destinations from the backend's path formats (``formats`` override them),
        sources hashed, files already in place left out, LIBRARY-MOVE-5 conflicts filled
        in. Only reads the filesystem (LIBRARY-MOVE-4). ``overrides`` are field values the
        destinations are computed with instead of the stored ones, never stored: a preview
        of a change not made yet (F-ARTIST-VARIANTS ARTIST-VARIANTS-12b)."""
        ...

    def copy_file(self, effect: FileEffect) -> FileEffect:
        """``planned`` -> ``copied``: copy to a temporary name beside ``dst``, fsync, verify
        size and SHA-256, rename (LIBRARY-MOVE-8). In ``move`` mode on one filesystem it may
        rename instead and return ``done``. Never overwrites; raises ``FileMoveError``."""
        ...

    def remove_source(self, effect: FileEffect) -> FileEffect:
        """``copied`` -> ``done`` for ``move``: removes ``src`` only once ``dst`` exists and
        matches ``sha256``. Raises ``FileMoveError`` otherwise."""
        ...

    def set_paths(self, effects: Sequence[FileEffect]) -> None:
        """Point the library at each tracked effect's ``dst`` (items, album art)."""
        ...

    def remove_emptied_folders(self, sources: Sequence[str], roots: Sequence[str]) -> list[str]:
        """After an album's files all moved: remove the folders ``sources`` left empty,
        each source's own folder and then its parents while inside one of ``roots``,
        never a root itself (LIBRARY-MOVE-11). Returns the removed folders."""
        ...

    def file_sha256(self, path: str) -> str | None:
        """The file's SHA-256, or ``None`` if it doesn't exist."""
        ...

    def file_stat(self, path: str) -> tuple[int, str] | None:
        """The file's size and SHA-256, or ``None`` if it doesn't exist."""
        ...

    def reconcile_file(self, effect: FileEffect) -> FileEffect:
        """After a crash: the effect's state from the filesystem, temporary files removed
        (LIBRARY-MOVE-12). Never deletes anything else."""
        ...
