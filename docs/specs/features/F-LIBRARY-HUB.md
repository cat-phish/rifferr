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
  matching the found items rather than scanning the entire library. Album lookups by ID
  return the album folder when tracks are excluded.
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
- LIBRARY-HUB-13: The `Browse` tab MUST show a letter bar (`#`, `A`–`Z`) for slicing the
  library by album artist initial. Clicking a letter MUST select that letter; shift-clicking a
  second letter MUST select the range between the two, in either order; `Clear` removes the
  selection. A selection MUST add exactly one beets
  [regular expression query](https://beets.readthedocs.io/en/stable/reference/query.html#regular-expressions)
  term on `albumartist` (which items carry too) to the typed query, joined with a space (AND).
  The term MUST:
  - match case-insensitively (`(?i)`);
  - skip one leading word from the profile's `ui.letter_bar.skip_words` (default `["The"]`,
    matched case-insensitively and followed by a space), so `The Beatles` falls under `B`
    and **only** `B`; a name that is just a skip word, or `The The`, falls under its next word
    or `T` as the regex gives; `Theatre of Tragedy` stays under `T`;
  - put accented initials under their base letter: each letter's character class also lists
    every Latin letter (U+00C0–U+024F) whose Unicode NFD decomposition starts with it, so
    `Ólafur Arnalds` falls under `O` (derived at runtime). Latin letters with no decomposition
    MUST use a fixed fold table: `Ø Œ`→`O`, `Æ`→`A`, `Ł`→`L`, `Đ Ð`→`D`, `Þ Ŧ`→`T`, `ß`→`S`,
    `ı`→`I`, `Ħ`→`H`, `Ŋ`→`N`, `ĸ`→`K` (a Unicode fact, not a user setting; no dependency);
  - for `#`, match names whose first character after any skip word is not a letter covered
    by `A`–`Z` above (digits, symbols, other scripts).
  That combined query MUST be what the grid, pagination, bulk actions, `Run workflow / script`
  and `Save…` use; a selection change MUST reset the page offset to 0. The letter term MUST NOT
  be written into the query box, and clearing either one MUST leave the other as is.

Batch actions on every match (asked for by the author, 2026-12-03):
- LIBRARY-HUB-14: `Run workflow / script` and the quick actions MUST offer the scope "All N
  matching" (N from the grid's `matched`) next to the ticked rows. "All N matching" MUST start
  the run with `library.select` `all: true` on the Browse query (typed query AND letter bar,
  LIBRARY-HUB-13) instead of today's fixed `limit: 200`. The confirm dialog MUST show N and the
  query. The API bodies MUST accept `all: true` (exclusive with `limit`, as `library.select`).
- LIBRARY-HUB-15: When every row on the page is ticked and more rows match, the grid MUST offer
  "Select all N matching" (and "Clear selection"). With that selection, `Set field…` and
  `Delete field…` MUST NOT build a client-side manual ChangeSet; they MUST call
  `POST /api/profiles/{profile}/library/bulk-edit {query, scope, set: {field: value} | delete:
  [field]}`, which starts an in-place run: `library.select` (`all: true`) then `tags.script`
  with the equivalent inline `set` / `delete` actions and `apply: review`. Values and field
  names MUST be JSON-encoded into the run source (as `library_run_source`), field names checked
  against the protected fields (LIBRARY-HUB-11) and the query refused if it contains `{{`.
- LIBRARY-HUB-16: A run started from the Library page (workflow label `library:…` or
  `script:…`: bulk edit, Run workflow / script, quick actions) whose single step proposed more
  than `BULK_REVIEW_MIN` (50) ChangeSets MUST appear in the review queue as ONE bulk item
  instead of one card per ChangeSet. Every other run (workflows, imports, triggers) MUST keep
  one card per ChangeSet whatever its size (author, 2026-12-03). The bulk item shows: per
  field, the change counts (`old → new` value pairs, most frequent first, top 20, plus how
  many albums), 20 sample albums with their full diff, and a paginated full list
  (`GET /api/runs/{id}/changes?offset=&limit=` from the journal, no worker round-trip per
  album). Each album in the full list MUST have its own `Accept` / `Reject` (REVIEW-QUEUE-4).
  The item's `Accept all` / `Reject all` MUST decide only the still-undecided ChangeSets, via
  the run-level decision (REVIEW-QUEUE-7), after a confirmation naming how many. Afterwards
  the run page offers `Undo this run` (REVIEW-QUEUE-8). Conflicted ChangeSets stay listed
  separately, as today.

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

Letter bar (LIBRARY-HUB-13), typed query `genre:metal`, default `skip_words: ["The"]`
(`⟨B⟩` stands for `B` plus its accented forms, e.g. `bḃ…`; `⟨A-F⟩` likewise for each letter):

| Selection | Query sent |
|---|---|
| none | `genre:metal` |
| `B` | `genre:metal albumartist::(?i)^(?:(?:The) \|(?!(?:The) ))[⟨B⟩]` |
| `A`, shift-click `F` (or the reverse) | same shape with `[⟨A-F⟩]` |
| `#` | same shape with `[^⟨A-Z⟩]` |

| Album artist | Letter |
|---|---|
| `The Beatles` | `B` only |
| `Theatre of Tragedy` | `T` |
| `Ólafur Arnalds` | `O` |
| `10cc`, `+44` | `#` |
| `Øystein`, `Œuvre` | `O` |
| `Ærosmith` | `A` |

```yaml
# profile.yaml
ui:
  letter_bar:
    skip_words: [The, Die, Les]   # default [The]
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
None (approved 2026-12-02). LIBRARY-HUB-13 added and approved 2026-12-03. LIBRARY-HUB-14 .. -16 added and approved 2026-12-03.

## Tasks
- [x] Core models (`core/library.py`, `core/profile.py`, `engine/manual.py`)
- [x] Backend protocol + `FakeBackend` + `BeetsBackend` (uninitialized read-only DB, fast `browse`, `album_art_info`, `library_stats`, `find_duplicates`, `preview_path_drift`)
- [x] Read-only worker + main worker jobs (`library_remove`, `library_promote`)
- [x] Settings round-trip for `saved_queries` + content-hash trust for `library_commands`
- [x] API routes (`/library/*` and `/albums/{id}/art?thumb=1`)
- [x] Regenerate schemas & TS API client
- [x] Frontend Library Hub (`LibraryOverview`, `LibraryBrowse`, `LibraryActions`, `TagGrid` optimizations)
- [x] Backend + frontend tests covering `LIBRARY-HUB-1` to `LIBRARY-HUB-12`
- [x] Letter bar in `Browse` (LIBRARY-HUB-13): `ui.letter_bar.skip_words` in profile model + `ProfileSummary` (regenerate schemas & TS client), `LibraryBrowse` letter bar + Vitest, beets contract test pinning the regex (case, skip word, accents, `#`), Playwright step
- [x] All-matches scope for Run workflow / script and quick actions (LIBRARY-HUB-14)
- [x] Select all N matching + `library/bulk-edit` route (LIBRARY-HUB-15)
- [x] Bulk review item + `GET /api/runs/{id}/changes` (LIBRARY-HUB-16); cross-reference in F-REVIEW-QUEUE
