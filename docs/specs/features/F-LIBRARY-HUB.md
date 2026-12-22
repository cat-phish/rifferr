# F-LIBRARY-HUB: Library hub, fast browsing, read-only DB resilience and library actions
Status: Implemented
Milestone: M5

## Context
Amended 2026-12-21 by F-ALBUM-EDIT. Edit… combines sets and removals in one form.
One reviewed tag step covers all fields before the optional move. In track scope
the selection says “all matching tracks” because the page count measures albums.

The `/library` page (F-TAG-GRID) previously auto-ran an empty query for 1,000 full album
snapshots on every page load, opened the beets DB twice per query, ran N+1 track queries
and disk SHA-256 hashes for every album's cover art, and failed with `attempt to write a
readonly database` on profiles whose `library.db` had not been initialized yet (such as a
fresh `listen` profile).

This spec turns `/library` into a fast, tabbed Library hub (Overview, Browse, Actions)
without breaking existing tag-grid capabilities (F-TAG-GRID) or in-place workflows
(F-IN-PLACE). Approved by the author (2026-12-02). LIBRARY-HUB-17 .. -24 (move files after
a bulk edit, and the same folder rules for the "Out-of-place paths" card) were approved as
an amendment on 2026-12-20. All behaviors are implemented.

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
  Enter/Search button plus debounced query, and provides bulk actions (`Edit…`,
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
  "Select all N matching" (and "Clear selection"). With that selection, `Edit…` and
  `Delete field…` MUST NOT build a client-side manual ChangeSet; they MUST call
  `POST /api/profiles/{profile}/library/bulk-edit` with query, scope and 1–50 distinct fields
  across `set` and `delete` (ALBUM-EDIT-4). The run uses `library.select` (`all: true`) then `tags.script`
  with the equivalent inline `set` / `delete` actions and `apply: review`. Values and field
  names MUST be handled as literals using run variables and JSON encoding, field names checked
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

### Move files after a bulk edit, and shared folder rules (approved 2026-12-20)
Why: renaming an artist that is already in the library (for example two different bands
both tagged "Culture Shock", one renamed to "Culture Shock (2)") changes `albumartist` and
`albumartist_sort`, which the folder names are built from. Today bulk edit changes the tags
only, so the folders keep the old name. A profile's folder rules usually live in a workflow's
`library.move` step (the author's `main.yaml` `final-move`), not in the beets config's
`paths:`, so the move has to reuse that step's settings instead of beets' (author,
2026-12-20: no copy of the rules in the beets config, no separate rename workflow).

- LIBRARY-HUB-17: `profile.yaml` `ui.move_with` MUST accept an optional string
  `<workflow file>#<step id>` (example: `main.yaml#final-move`), naming a `library.move` step
  in a workflow file of the profile's `workflows/` folder. Loading the profile MUST check only
  the shape: one `#`, a plain file name ending in `.yaml` or `.yml` (no `/`, `\` or `..`), and
  a non-empty step id; anything else is a profile validation error. Whether the file and step
  exist is checked when the setting is used (LIBRARY-HUB-18), because workflow files change
  without a profile reload.
- LIBRARY-HUB-18: `GET /api/profiles/{profile}/library/config` MUST add `move_with: {value,
  problem} | null` (null when `ui.move_with` is not set). `problem` is null when the named
  file loads as a valid workflow (C-WORKFLOW validation) and has a step with that id whose
  `uses` is `library.move`; otherwise it is one plain sentence naming what is wrong, for
  example "main.yaml has no step final-move" or "step final-move in main.yaml is
  tags.script, not library.move".
- LIBRARY-HUB-19: When `move_with` is set with no problem, the `Edit…` and
  `Delete field…` dialogs MUST show a checkbox "Move files to match", unticked by default,
  with a hint naming the step and saying that the move needs no second review, for example
  "Folders move automatically, using the folder rules of final-move in main.yaml, as soon as
  you accept the tag change." While it is ticked, the dialog's confirm button MUST read
  "Edit and move" instead of its usual label. When `move_with` is set with a problem, the checkbox MUST be shown disabled
  with the problem as its hint. When `move_with` is not set, the checkbox MUST NOT be shown.
- LIBRARY-HUB-20: `POST /library/bulk-edit` MUST accept `move: true` (default `false`) and
  `album_ids` (1 to 1000 beets album ids) as an alternative to `query` (give exactly one of a
  non-empty `query` or `album_ids`; `422` otherwise). With `album_ids`, `library.select` MUST
  select exactly those albums. With the checkbox ticked, the dialog MUST call bulk-edit for
  both selections: "Select all N matching" sends `query` (as LIBRARY-HUB-15), ticked rows
  send `album_ids`, instead of the client-side manual ChangeSet (TAG-GRID-8). With the
  checkbox unticked, both keep today's behavior.
- LIBRARY-HUB-21: With `move: true`, the server MUST check `ui.move_with` again as
  LIBRARY-HUB-18 and refuse with `409 move_with_invalid` (the problem sentence as the message)
  when it is unset or has a problem. Otherwise the run MUST be `library.select` →
  `tags.script` (unchanged from LIBRARY-HUB-15) → a third step `id: move`, `uses:
  library.move`, `apply: auto`, `mode: move`, whose `with:` copies exactly `paths`,
  `directory`, `artifacts` and `art_in_subfolders` from the named step (keys the step leaves
  out stay out, so S-LIBRARY-MOVE's defaults apply). `stamp`, `when`, `show`, `mode` and
  `apply` MUST NOT be copied: a copied `stamp` such as `{field: date_added}` would reset the
  date an album entered the library. `{{ vars.* }}` in the copied `directory` MUST resolve as
  in a run of the named workflow: the profile's `vars`, then that workflow's declared defaults
  (PROFILE-6). The move step runs for each album after its tag ChangeSet was accepted, so it
  plans folders from the new tags; a rejected tag ChangeSet ends that album's lane before the
  move. With `scope: item`, the whole album of each matched track is moved. The move is
  automatic (author, 2026-12-20): accepting the tag change is the decision for both.
- LIBRARY-HUB-21a (author, 2026-12-20): Because the move needs no review of its own, the run
  MUST say clearly that it will happen. Every tag ChangeSet card from such a run, and the
  bulk item (LIBRARY-HUB-16), MUST show the notice "Accepting also moves the album's folder
  to match the new tags (folder rules: final-move in main.yaml)", with the step and file from
  `ui.move_with`. After the move, the run page MUST list each moved album's old → new folder
  (from its FileChangeSet, LIBRARY-MOVE-16), and `Undo this run` stays available.
- LIBRARY-HUB-22: An album the run selected whose files lie outside the resolved `directory`
  MUST NOT be moved (it is never moved in from outside, as ARTIST-VARIANTS-12d). Its tag
  change still goes to review as usual. The move step MUST skip it without proposing a
  FileChangeSet and log "<albumartist> - <album>: outside the library folder, not moved"; the
  run page MUST list these albums under the move step. An album with an unfinished lane in
  another run of the profile (for example waiting in staging) is handled the same way: its own
  `library.move` step files it later.
- LIBRARY-HUB-23: Moves are planned, checked and applied by S-LIBRARY-MOVE: conflicts
  (LIBRARY-MOVE-5) still stop that album as a move conflict in the review queue
  (LIBRARY-MOVE-5a) even though the step is `apply: auto`, an old artist folder left empty
  is removed (LIBRARY-MOVE-11), and `Undo this run` moves the files back before restoring the
  tags (LIBRARY-MOVE-13 .. -15, REVIEW-QUEUE-8).
- LIBRARY-HUB-24 (author, 2026-12-20): When `ui.move_with` is set, the Actions tab's
  "Out-of-place paths" card MUST use the named step's folder rules instead of the beets
  config's `paths:`, so it agrees with new imports and with bulk-edit moves:
  - The check (`GET /library/path-drift`, LIBRARY-HUB-6) MUST compute each album's expected
    folder from the copied `paths` and resolved `directory` (as LIBRARY-HUB-21).
  - The card's Move button (`POST /library/actions/run` `kind: move`, LIBRARY-HUB-10) MUST
    add the same copied keys to its `library.move` step (`paths`, `directory`, `artifacts`,
    `art_in_subfolders`; never `stamp`). It keeps `apply: review`, as today.
  - Albums outside the resolved `directory`, or with an unfinished lane in another run, MUST
    be listed by the check apart from the drifted ones, as "outside the library folder", and
    never moved (as LIBRARY-HUB-22).
  - The card's description MUST name the rules it uses, for example "Compares each album's
    folder with the folder rules of final-move in main.yaml".
  - When `ui.move_with` has a problem (LIBRARY-HUB-18), both endpoints MUST refuse with
    `409 move_with_invalid` and the card MUST show the problem with Check and Move disabled.
    They MUST NOT fall back to the beets config's `paths:`, because that layout can differ
    from the profile's real one.
  - When `ui.move_with` is not set, the card keeps today's behavior (beets config `paths:`).

## Interfaces
- Core models (`rifferr.core.library`): `FormatCount`, `RecentAlbum`, `LibraryAttention`,
  `LibraryStats`, `DuplicateEntry`, `DuplicateGroup`, `DuplicateScope`, `DriftedAlbum`,
  `PathDriftResult`, `PruneScanAlbum`, `PruneScanResult`.
- Profile settings (`rifferr.core.profile`): `SavedQuery`, `LibraryCommand`, `move_with`
  (LIBRARY-HUB-17) on `UiSettings`.
- API models: `LibraryBulkEditBody` gains `move` and `album_ids` (LIBRARY-HUB-20);
  `LibraryConfigOut` gains `move_with: {value, problem} | null` (LIBRARY-HUB-18).
- Error code `409 move_with_invalid` on `POST /library/bulk-edit` (LIBRARY-HUB-21), and on
  `GET /library/path-drift` and `POST /library/actions/run` `kind: move` (LIBRARY-HUB-24).
- Step parameters used by the app-built runs: `library.select` `album_ids` (exactly these
  albums, LIBRARY-HUB-20) and `library.move` `in_library_only` (skip and log albums outside
  the library folder or held by another run, LIBRARY-HUB-22, -24). The copied `directory`
  is put into the run already resolved, escaped as literal text.
- `QueueItem.notice`: a Library-page run's workflow description, shown on its tag cards and
  bulk item (LIBRARY-HUB-21a).
- `PathDriftResult` gains the albums outside the library folder (LIBRARY-HUB-24); the
  backend's `preview_path_drift` and the read-only `library.path_drift` job take optional
  `paths` and `directory`.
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
  - `POST /library/bulk-edit` (`202`; `move`, `album_ids`, LIBRARY-HUB-20)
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

Move files after a bulk edit (LIBRARY-HUB-17 .. -21). With this profile setting, ticking
the two "Culture Shock" albums of the second band, choosing `Edit…` with
`albumartist` = `Culture Shock (2)` and `albumartist_sort` = `Culture Shock (2)`, and ticking
"Move files to match" sends:

```yaml
# profile.yaml
ui:
  move_with: main.yaml#final-move
```

```json
{"album_ids": [412, 977], "scope": "album", "move": true,
 "set": {"albumartist": "Culture Shock (2)", "albumartist_sort": "Culture Shock (2)"}}
```

The run's third step copies `paths`, `directory: "{{ vars.library }}"`, `artifacts` and
`art_in_subfolders` from `final-move`, but not its `stamp: {field: date_added}` or `show`.
Both tag cards in the review queue carry the notice "Accepting also moves the album's folder
to match the new tags (folder rules: final-move in main.yaml)". Accepting a card moves that
album at once, and the run page then lists the folder change, for example
`/music/library/Culture Shock/Some Album (1986) [FLAC]` →
`/music/library/Culture Shock (2)/Some Album (1986) [FLAC]`.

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
- `ui.move_with` names only a file inside the profile's `workflows/` folder (no path
  separators or `..`, LIBRARY-HUB-17), and only the four listed `library.move` keys are
  copied into the bulk-edit run (LIBRARY-HUB-21). `library.move` is not a trust-gated step,
  and the copied `paths` are beets templates evaluated by the backend as in any move step
  (LIBRARY-MOVE-2), so the run needs no workflow trust. Destinations outside `directory`
  stay conflicts (LIBRARY-MOVE-5), and albums outside it are never moved in
  (LIBRARY-HUB-22).

## Non-goals
- Editing `ui.library_commands` from the UI (configured in `profile.yaml` and trusted via UI).
- Editing `ui.move_with` from the UI; it is set in `profile.yaml`.
- Moving files from the client-side manual ChangeSet path (TAG-GRID-8): a move always goes
  through a bulk-edit run, so it gets a run page, review of the tag change and
  `Undo this run`.
- A preview of each album's new folder on the tag card before accepting; the card names the
  folder rules, and the run page shows the result (author, 2026-12-20).
- Full-text search indexing outside beets' own SQLite query engine.

## Open questions
LIBRARY-HUB-1 .. -16: none (approved 2026-12-02; -13 .. -16 approved 2026-12-03).

LIBRARY-HUB-17 .. -24 (approved 2026-12-20), both settled by the author:
1. Settled (author, 2026-12-20): the move is automatic once the tag change is accepted, and
   the UI says so clearly (LIBRARY-HUB-19, -21, -21a).
2. Settled (author, 2026-12-20): the "Out-of-place paths" check and its Move button also use
   `ui.move_with` when it is set (LIBRARY-HUB-24).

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
- [x] `ui.move_with` in `UiSettings` with shape validation (LIBRARY-HUB-17) + `move_with` status in `GET /library/config` (LIBRARY-HUB-18)
- [x] `LibraryBulkEditBody` `move` + `album_ids`; run source with the copied `library.move` step, no `stamp` (LIBRARY-HUB-20, -21); regenerate schemas & TS client
- [x] "Folders move automatically" notice on the tag cards and bulk item, old → new folders on the run page (LIBRARY-HUB-21a)
- [x] Outside-folder and in-pipeline albums skipped by the move with a logged reason, listed on the run page (LIBRARY-HUB-22)
- [x] `Edit…` / `Delete field…` "Move files to match" checkbox and its disabled/hidden states (LIBRARY-HUB-19, -20) + Vitest
- [x] "Out-of-place paths" check and Move use `ui.move_with` (`preview_path_drift` + `library.path_drift` take `paths`/`directory`; outside-folder list; card text; 409 and disabled state) (LIBRARY-HUB-24)
- [x] Backend tests naming LIBRARY-HUB-17 .. -24; Playwright: rename two albums' album artist with the move ticked, check the notice, accept, check the new folders and undo
- [x] Set `ui.move_with: main.yaml#final-move` in `examples/profiles/main/profile.yaml`
