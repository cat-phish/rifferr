# F-LIBRARY-HUB: Library hub, fast browsing, read-only DB resilience and library actions
Status: Implemented
Milestone: M5

## Context
The `/library` page (F-TAG-GRID) previously auto-ran an empty query for 1,000 full album
snapshots on every page load, opened the beets DB twice per query, ran N+1 track queries
and disk SHA-256 hashes for every album's cover art, and failed with `attempt to write a
readonly database` on profiles whose `library.db` had not been initialized yet (such as a
fresh `listen` profile).

This spec turns `/library` into a fast, tabbed Library hub (Overview, Browse, Actions)
without breaking existing tag-grid capabilities (F-TAG-GRID) or in-place workflows
(F-IN-PLACE). Approved by the author (2026-12-02).

Architecture: §4 (tag grid), §8 (LibraryBackend, read-only worker, security).

## Behavior
- LIBRARY-HUB-1: Opening `BeetsBackend` in read-only mode against a missing, zero-byte, or
  uninitialized (no `albums` table) `library.db` MUST NOT fail with `attempt to write a
  readonly database`: read operations (`query`, `count`, `browse`, `library_stats`,
  `find_duplicates`, `preview_path_drift`, `album_art_info`, `library_files`) MUST return
  empty results, and `library_stats` MUST set `db_initialized: false`. When an existing
  initialized DB still fails read-only open with `sqlite3.OperationalError`, the `QueryError`
  message MUST distinguish unwritable permissions/mount from a schema needing a writable open.
- LIBRARY-HUB-2: `GET /api/profiles/{profile}/library` MUST accept `offset` (default 0,
  `>= 0`), `include_items` (default true; false skips loading items per album in album scope
  and populates `item_counts`), and `include_art_hash` (default true; false skips disk
  SHA-256 hashing of cover files). `BeetsBackend.browse` MUST open the library once per page
  request, count and slice in one pass (using SQL `COUNT(*)` for unfiltered album queries),
  batch-load item counts in a single SQL query, and in `item` scope load only the albums
  matching the found items rather than scanning the entire library.
- LIBRARY-HUB-3: `GET /api/albums/{album_id}/art` MUST accept `thumb=true` to return a
  resized thumbnail (at most 128×128, preserving aspect ratio) with a distinct ETag.
  `BeetsBackend.album_art_info` MUST look up the album's art path and hash without loading
  items. The tag grid MUST request thumbnails with `thumb=1` and MUST NOT request `/art`
  for albums that have neither `art_sha256` nor a non-empty `artpath`.
- LIBRARY-HUB-4: `GET /api/profiles/{profile}/library/stats` (read-only worker
  `library.stats`) MUST return `LibraryStats`: album count, item count, distinct albumartist
  count, total duration in seconds, format breakdown, up to 15 recently added albums (without
  disk I/O), attention counts (`missing_art`, `missing_year`, `missing_genre`), configured
  plugin names, and `db_initialized`.
- LIBRARY-HUB-5: `GET /api/profiles/{profile}/library/duplicates` (read-only worker
  `library.duplicates`) MUST find duplicate groups by `album` (albumartist + album),
  `mb_albumid`, or `item` (artist + title), optionally narrowed by a beets query, without
  writing anything.
- LIBRARY-HUB-6: `GET /api/profiles/{profile}/library/path-drift` (read-only worker
  `library.path_drift`) MUST compare matching albums' current item paths against expected
  destination paths (read-only) and return drifted albums with current and expected folders.
- LIBRARY-HUB-7: `POST /api/profiles/{profile}/library/prune-scan` (read-only worker
  `library.prune_scan`) MUST scan matching albums for missing files on disk (using
  `library.prune`'s existence rules: unreadable/unmounted paths count as present) and return
  `missing` (all files gone) and `partial` (some files gone) albums without removing anything.
- LIBRARY-HUB-8: `POST /api/profiles/{profile}/library/remove` MUST accept `album_ids` (1 to
  500) and `delete_files` (default false), queue a `library_remove` worker job that removes
  each album via `backend.remove_album` with `album_removals` journal records, and emit
  `job.finished` on the profile SSE stream.
- LIBRARY-HUB-9: `GET /api/profiles/{profile}/library/promote-targets` MUST list other valid
  profiles and their configured watched inbox folders. `POST /api/profiles/{profile}/library/promote`
  MUST reject any `target_folder` that is not a watched inbox folder of `target_profile`
  (`400 bad_request`), queue a `library_promote` worker job that safely copies each album
  folder into `target_folder` without overwriting an existing destination, and removes the
  source album (`delete_files=True`, journaled) only when `remove_source=True` and the copy
  succeeded.
- LIBRARY-HUB-10: `POST /api/profiles/{profile}/library/actions/run` MUST launch tracked
  runs for built-in library actions (`adopt`, `move`, `prune`, `covers`, `replaygain`,
  `beet_write`, `beet_update`, `beet_mbsync`, `plugin_check`) and profile-configured custom
  commands (`custom_command`). Mutating `beets.command` actions (`replaygain`, `beet_write`
  without `dry_run`, `beet_update` without `dry_run`, `beet_mbsync`) MUST require explicit
  `confirm: true`. `plugin_check` MUST allow only read-only checks (`missing`, `bad`, `check`)
  and reject plugins not configured in the profile.
- LIBRARY-HUB-11: `profile.yaml` `ui.saved_queries` and `ui.library_commands` MUST be parsed
  and validated (refusing `import`, `config`, and `edit` subcommands as BEETS-COMMAND-3).
  `GET /api/profiles/{profile}/library/config` MUST return saved queries, library commands
  with their content SHA-256 and trust state, and `changes.protect`. `PUT /api/profiles/{profile}/library/saved-queries`
  MUST persist saved queries via `ruamel.yaml` round-trip. Custom `ui.library_commands` MUST
  require content-hash trust (`POST /api/profiles/{profile}/library/commands/trust`) before
  running.
- LIBRARY-HUB-12: The `/library` UI MUST offer three tabs (`Overview`, `Browse`, `Actions`),
  defaulting to `Overview` unless `?query=` or `?tab=browse` is present in the URL.
  `Overview` displays stats, format counts, clickable attention chips, saved queries (with
  add/remove), and recently added albums. `Browse` uses pagination (default limit 100),
  lazy-loads album items on Expand, skips art requests for albums without art, supports
  Enter/Search button plus debounced query, and provides bulk actions (`Set field`,
  `Delete field`, `Run workflow / script`, `Promote to profile`, `Remove from library`).
  `Actions` surfaces Prune scan, Duplicates finder, Path drift check, Plugin checks, Adopt
  folder, In-place workflow/script launcher, Tag sync (`write`, `update`, `mbsync`),
  Backfills (`covers`, `replaygain`), and trusted Custom `beet` commands.

## Interfaces
- Core models (`rifferr.core.library`): `FormatCount`, `RecentAlbum`, `LibraryAttention`,
  `LibraryStats`, `DuplicateEntry`, `DuplicateGroup`, `DuplicateScope`, `DriftedAlbum`,
  `PathDriftResult`, `PruneScanAlbum`, `PruneScanResult`.
- Profile settings (`rifferr.core.profile`): `SavedQuery`, `LibraryCommand` on `UiSettings`.
- Backend protocol (`rifferr.backends.base`): `browse`, `album_art_info`, `library_stats`,
  `find_duplicates`, `preview_path_drift`, `configured_plugins`.
- Read-only worker kinds: `library.stats`, `library.duplicates`, `library.path_drift`,
  `library.prune_scan`.
- Main worker job kinds: `library_remove`, `library_promote`.
- HTTP routes under `/api/profiles/{profile}/library`:
  - `GET /library` (`offset`, `include_items`, `include_art_hash`)
  - `GET /library/stats`
  - `GET /library/config`
  - `PUT /library/saved-queries`
  - `POST /library/commands/trust`
  - `GET /library/duplicates`
  - `GET /library/path-drift`
  - `POST /library/prune-scan`
  - `POST /library/remove` (`202`)
  - `GET /library/promote-targets`
  - `POST /library/promote` (`202`)
  - `POST /library/actions/run` (`202`)
- `GET /api/albums/{album_id}/art?profile=&thumb=true`

## Examples
```yaml
# profile.yaml
ui:
  saved_queries:
    - name: Missing art
      query: "^artpath::."
      scope: album
  library_commands:
    - name: List lossless
      command: ls
      args: ["-a", "-f", "$albumartist - $album"]
      query: "format:FLAC"
      read_only: true
```

## Extensibility
- Saved queries and custom `beet` commands are profile data (`profile.yaml`), never hardcoded.
- Stats, browse, duplicates, and path drift go through `LibraryBackend` so other backends
  can implement them cleanly.

## Security & safety
- All mutating endpoints stay JSON-only behind F-SECURITY Host/Origin/auth middleware.
- `library/promote` only allows copying into another profile's configured watched inbox
  folder, never an arbitrary filesystem path, and never overwrites an existing folder.
- Custom `ui.library_commands` require explicit content-hash trust before execution, and
  refuse `import`, `config`, and `edit`.
- Mutating built-in `beets.command` actions require explicit `confirm: true` and respect
  `changes.protect`.

## Non-goals
- Editing `ui.library_commands` from the UI (configured in `profile.yaml` and trusted via UI).
- Full-text search indexing outside beets' own SQLite query engine.

## Open questions
None (approved 2026-12-02).

## Tasks
- [x] Core models (`core/library.py`, `core/profile.py`, `engine/manual.py`)
- [x] Backend protocol + `FakeBackend` + `BeetsBackend` (uninitialized read-only DB, fast `browse`, `album_art_info`, `library_stats`, `find_duplicates`, `preview_path_drift`)
- [x] Read-only worker + main worker jobs (`library_remove`, `library_promote`)
- [x] Settings round-trip for `saved_queries` + content-hash trust for `library_commands`
- [x] API routes (`/library/*` and `/albums/{id}/art?thumb=1`)
- [x] Regenerate schemas & TS API client
- [x] Frontend Library Hub (`LibraryOverview`, `LibraryBrowse`, `LibraryActions`, `TagGrid` optimizations)
- [x] Backend + frontend tests covering `LIBRARY-HUB-1` to `LIBRARY-HUB-12`
