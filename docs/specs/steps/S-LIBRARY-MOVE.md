# S-LIBRARY-MOVE: `library.move` step (journaled rename, move and copy)
Status: Implemented
Milestone: M5

## Context
The reference checklist ends by renaming files with foobar2000 file operations, renaming the
Collaboration/Splits/Compilations/Soundtracks folders and copying the result into the library
(docs/original-checklist.md "Run file operations…", "Rename Collaboration, Splits…", "Copy files
into library"; coverage rows 5, 15, 18, 19).

Today the only way to move files is a `beets.command move` step (S-BEETS-COMMAND), which bypasses
the journal and can't be undone (C-CHANGESET non-goal, C-JOURNAL non-goal). The author imports in
place, reviews, and only then moves albums into the library, and relies on undo (decision
2026-11-18). So moving files becomes a first-class, journaled operation:

- Destinations are computed by beets itself (`Item.destination()` with the profile's beets
  `paths:` formats, `replace:` rules and template functions). Rifferr doesn't invent a path
  language (non-negotiable 2: check what beets already does).
- The plan is a **FileChangeSet**: the list of `(item, old path, new path)` moves for one album.
  It follows the same propose → review/apply → journal → undo path as tag ChangeSets
  (non-negotiable 3). The journal is written before any file is touched.
- Undo never removes the only copy of a file (author's rule, 2026-11-14).

Architecture §2 (ChangeSets, journal), §3 (step types), §8 (backend protocol).

This spec amends three Implemented specs; the amendments are listed under *Tasks* and only take
effect when this spec is Approved:
- C-CHANGESET: drop the non-goal "File operations (move, rename, delete) in ChangeSets" for
  move/copy (delete stays a non-goal); add the `files` change kind.
- C-JOURNAL: file effects, their per-file states, crash recovery and undo rules.
- C-BACKEND: a `move` capability with `plan_moves` and `apply_moves`.

## Behavior
### Parameters
- LIBRARY-MOVE-1: The step MUST accept `mode` (`move` or `copy`, default `move`), `apply`
  (C-WORKFLOW WORKFLOW-3 policy, default `review`), `when` (a backend query narrowing the run's
  albums, default all), `paths` (optional ordered list of `{query, format}` overriding the
  profile's beets `paths:` for this step; first matching query wins, `default` last, exactly as
  beets' `paths:` resolves) and `directory` (optional destination root overriding beets'
  `directory`; `{{ }}` interpolated), `artifacts` (ordered rules for untracked files in the
  album folder that travel with the album: each a glob string, or `{match, to}` where `match`
  is a glob list matched case-insensitively relative to the album folder and `to` is a
  sub-folder of the destination album folder; the first matching rule wins; default `["*"]`,
  i.e. every untracked file at its current relative path; `[]` moves audio and art only),
  `art_in_subfolders` (optional boolean, default `false`: also copy the album's cover into every
  track subfolder such as `Disc 1/`, `Disc 2/`, LIBRARY-MOVE-6c) and
  `stamp` (optional
  `{field, format}`: a field set to the move date, default format `%Y-%m-%d`).
- LIBRARY-MOVE-2: `paths` formats and queries MUST be beets template / query syntax evaluated by
  the backend, never `{{ }}` interpolation (Conventions: never mix evaluators). `{{ }}` is allowed
  only in `directory`.

### Planning
- LIBRARY-MOVE-3: For each selected album, the step MUST ask the backend for the destination of
  every item (and of the album's art file, if any) and propose one FileChangeSet per album
  containing only files whose destination differs from their current path. An album with no
  differing files proposes nothing and logs "already in place".
- LIBRARY-MOVE-4: Planning MUST NOT touch the filesystem except to read (`stat`, existence).
- LIBRARY-MOVE-5: Planning MUST stop the album as a conflict (LIBRARY-MOVE-5a) when: a destination lies
  outside `directory` after resolving `..` and symlinks; two items of the run map to the same
  destination; a destination file already exists and is not the item's own current file; or an
  album's destination folder already exists and is not that album's own current folder (no
  merging into another album's folder, even when no file name collides). The album goes to the
  review queue as a conflict naming the item or folder and the colliding path. Rifferr never
  overwrites and never adds beets' `.1` suffixes.
- LIBRARY-MOVE-5a: A conflicted album (LIBRARY-MOVE-5, or a path format that fails for one of its
  items) MUST wait in the review queue as a *move conflict* (queue kind `move`) that holds only
  its lane (LANES-14), listing each conflict and the source and destination folders. It keeps the
  step's resolved `with:` (mode, paths, directory, artifacts, stamp). Decisions:
  `POST /api/move-conflicts/{id}/decision {decision: retry|fail}`.
  - `retry` (`202 {job_id}`) plans the album again in the worker with the kept settings. Still
    conflicted: the item stays pending with the new conflicts and the job fails naming them.
    Already in place: the item resolves and the lane continues. Otherwise the FileChangeSet is
    applied at once through the journal (the retry is the review, as a cover choice is,
    COVERS-SEARCH-21) and the lane continues; a file that then fails fails the lane
    (LIBRARY-MOVE-10).
  - `fail` (`202 {job_id: null}`) ends the lane `failed` at once.
  The item is cancelled with its run, notifies like other queue items (NOTIFY-8), and emits
  `move.requested` / `move.resolved` (added 2026-11-18, author: question 3).
  (Amended 2026-12-21, F-EDITION-RENAMES EDITION-RENAMES-9 .. -12: the item also stores
  `rename`, the run album's current title and the library album in the destination folder or
  why it can't be renamed. `retry` accepts an optional `rename: {album_id, album}` for one of
  those albums. The worker rechecks it, journals the title change (for the album in the way,
  then its folder move with the kept settings, unstamped) and only then plans the original
  move again. A still-conflicted retry refreshes the folders, titles and album in the way.
  Items stored before this have no `rename` and offer plain Retry and Fail.)
- LIBRARY-MOVE-6: Untracked files in the album folder matching `artifacts` (rip logs, scans,
  `.cue`, …) MUST be planned as file effects of kind `artifact`, and are hashed, journaled,
  moved and undone exactly like audio files. Files in sub-folders count. A plain glob rule keeps
  the file's path relative to the album folder; a `{match, to}` rule puts it in `to` under the
  destination album folder, keeping only its file name unless two or more files in the album
  would flatten to the same path, in which case those colliding files keep their relative
  sub-folders under `to` (without doubling `to` if already inside it; any remaining name
  collision is still a conflict, LIBRARY-MOVE-5). The album's art file (beets `artpath`) is
  kind `art`, never an artifact, so artifact rules don't match it. `to` MUST be a relative path
  that stays inside the album folder. Files matching no rule stay behind for `files.cleanup`.
- LIBRARY-MOVE-6a: Because the step moves files itself, beets `move`/import hooks (e.g. the
  third-party `copyartifacts3` plugin) do not fire. `artifacts` replaces that plugin for this
  step; the safety report notes when the profile's beets config enables it. The safety report
  MUST list every `library.move` step as a `file_move` finding naming the mode, the destination
  directory and the artifact rules, plus one `file_move` note per `copyartifacts` /
  `copyartifacts3` plugin the profile's beets config enables (including `include:` files).
- LIBRARY-MOVE-6b: With `stamp`, the FileChangeSet MUST also carry an album-level tag change
  setting `stamp.field` to the apply date in `stamp.format`. It is journaled and undone with the
  moves, and written only once the album's files are all `done`.
- LIBRARY-MOVE-6c: With `art_in_subfolders: true`, when an album has a cover (`artpath`) and
  items whose destination folders sit below the album root (for example `Disc 1/`, `Disc 2/`),
  planning MUST also place a copy of the album's cover (same file name) into each such track
  subfolder as a journaled `artifact` effect (`mode: copy`, placed before the root art move so
  apply reads the source before it moves and undo restores the root art before removing the
  copies). Existing matching cover copies already sitting in source track subfolders carry along
  with their subfolder (or stay in place when unchanged) instead of matching `artifacts` rules.
  Single-disc albums and albums without a cover are unaffected. Review cards and bulk buttons
  still label a move carrying subfolder cover copies as a move (only all-copy FileChangeSets
  label as a copy).

### Apply
- LIBRARY-MOVE-7: Applying a FileChangeSet MUST first write a journal entry listing every
  planned file effect (`from`, `to`, `mode`, size and SHA-256 of the source) with state
  `planned`, then process the files one by one.
- LIBRARY-MOVE-8: Per file, `copy` MUST create the destination folder, copy to a temporary name
  in the destination folder, fsync, verify size and SHA-256 against the journal, rename to the
  final name, then update the library path. `move` does the same and then removes the source,
  only after the destination is verified. A same-filesystem `move` MAY use an atomic rename
  instead of copy + verify.
- LIBRARY-MOVE-9: After each file, the journal entry MUST record that file's state (`planned` →
  `copied` → `done`). The library's stored path changes only once the destination is verified.
- LIBRARY-MOVE-10: Any failure stops the album at that file. Files already `done` stay done; the
  album's lane fails with the journal entry marked `partial`, and the run log names every file
  and its state. Undo of a partial entry is allowed (LIBRARY-MOVE-13). (Amended, approved by the
  author 2026-12-02, B-121.) When no file moved, the FileChangeSet MUST end `rejected` with
  `resolved_by` "move failed: <error>", never `conflicted`: no field conflicted, and retrying the
  album's lane plans the move anew. `POST /api/changesets/{id}/repropose` MUST refuse a
  ChangeSet with files (`409`), and the review queue MUST NOT offer "Propose again" for one.
- LIBRARY-MOVE-11: (Amended, approved by the author 2026-12-01, B-120; was: never remove
  source folders.) Once every file of an album's FileChangeSet is `done` in `move` mode, the
  engine MUST remove the source folders the move left empty: each moved file's own folder,
  then its parents while they lie inside a library folder (beets `directory`) or the step's
  `directory`. It MUST NOT remove one of those roots, a folder with anything left in it (no
  clutter deletion), or any folder after a `copy` or a partial/failed apply. Removal never
  fails the apply; the removed folders are listed in `changeset.applied` as
  `removed_folders`. Undo recreates folders as it moves files back (LIBRARY-MOVE-13).
  Folders outside these roots (staging) keep their parents for `files.cleanup`
  (S-FILES-CLEANUP).

### Recovery and undo
- LIBRARY-MOVE-12: On worker start, a journal entry left in `planned` or `copied` state MUST be
  reconciled from the filesystem: a verified destination plus an existing source becomes
  `copied`, a verified destination with no source becomes `done`, and a temporary file is
  removed. Nothing is ever deleted unless a verified copy exists elsewhere.
- LIBRARY-MOVE-13: Undo MUST build the inverse plan (each `to` back to `from`) and run it through
  the same apply path. Before removing any file, undo MUST verify that the other copy exists and
  its SHA-256 matches; otherwise that file is skipped and reported, and the album stays in the
  review queue as "undo incomplete".
- LIBRARY-MOVE-14: Undo of a `copy` MUST remove the library copy only if the original still
  exists with a matching hash; it then restores the library path to the original. Undo never
  deletes a file that is the only copy.
- LIBRARY-MOVE-15: Undo MUST refuse when a destination file changed since the move (hash
  differs), unless the user forces it for that file. The refused undo job fails and its result
  names the files in `changed_files` (undo is a job, so not an HTTP 409; amended 2026-11-18).
  The run page's undo report (REVIEW-QUEUE-15) lists them with a checkbox each and "Undo
  anyway", which queues the undo again with `{force: [paths]}` (also accepted by the journal
  entry undo route). A forced moved file goes back as it is now; for a forced copy the changed
  library copy is removed only when the unchanged original is still there (LIBRARY-MOVE-14).

### Review
- LIBRARY-MOVE-16: In the review queue, a FileChangeSet MUST show per album the old and new
  folder, and per file the old and new name, with partial accept per album (not per file, so an
  album never ends up split across folders).
- LIBRARY-MOVE-16a (author, 2026-12-05): Each FileChangeSet review card MUST also include a
  browsable **destination file tree** built from its planned `dst` paths (audio tracks, cover
  art and artifacts under their destination folders, e.g. artist → album → `Disc N/` / `Art/`
  → files), alongside the existing old → new file diff table:
  - every folder level is individually collapsible and starts collapsed by default;
  - folder nodes show their name and file count; file leaves show their filename and kind
    (`track`, `cover`, `artifact`).
- LIBRARY-MOVE-16b (author, 2026-12-05): When a review stage holds one or more proposed
  FileChangeSets (e.g. `final-move`), the top of the stage MUST offer an optional **combined
  destination file tree** panel, collapsed by default (showing the album and file counts in
  its toggle header):
  - opening it merges all waiting FileChangeSets in that stage into one alphabetical folder
    tree rooted at their common destination directory (e.g. `/music/library`), so cross-album
    naming issues (artist folders, `ᐧCollaborations/`, suffix casing) stand out before any
    file moves into the library;
  - every level from artist down through album and subfolders (`Disc N/`, `Art/`) is
    individually collapsible and starts collapsed by default, with a level-cycle button that
    cycles expansion depth (`Collapsed` → `Artists` → `Albums` → `All files` → `Collapsed`,
    skipping depths that don't exist in that tree);
  - each album node provides a jump action that scrolls to that album's review card below so
    the reviewer can immediately approve it or send it back to an earlier step.
- LIBRARY-MOVE-17: `with: show: {album: [field, ...], item: [field, ...]}` names the fields the
  reviewer sees with each album; the step MUST copy it onto every FileChangeSet it proposes
  (`ChangeSet.show`). Field names are the backend's (beets fields and flexible attributes);
  nothing in the engine or UI lists tag names (author, 2026-11-22).
- LIBRARY-MOVE-18: A FileChangeSet in the review queue MUST show, above its files, the album's
  final check (author, 2026-11-22):
  - its current art at a readable size (about 300 px; click for full size) with its pixel
    dimensions, or "No cover"; a "Change cover" button opens the cover picker for the album;
  - the `show` album fields as a two-column table, then a track table with the `show` item
    fields, plus every field a ChangeSet of this run changed on the album or its items;
  - each field this run changed marked, with its value before the run on hover. "Before" is
    the earliest `old` value among the run's applied ChangeSets, else the file's tag from the
    run's import decision (`FolderItem.tags`, matched by disc and track) when one exists.
  `GET /api/changesets/{id}/before` returns those before values; it reads only the app DB.
- LIBRARY-MOVE-19: (Approved by the author, 2026-11-25, B-097.) A FileChangeSet of this step
  waiting in review MUST stay in step with its album. It keeps the step's resolved settings
  (`replan`, the same `MoveSettings` a move conflict keeps). When a manual ChangeSet or an
  undo is applied to that album, and again when the FileChangeSet is accepted, the worker
  MUST plan the album's move again: a different plan replaces the waiting FileChangeSet's
  files (and stamp) under the same id, so the same review item shows the new plan, and a
  `changeset.replanned` event names it. A plan that now conflicts (LIBRARY-MOVE-5) MUST NOT
  change anything; the review item keeps waiting, the conflict is logged, and accepting it
  MUST fail naming the conflict, moving no file. A move that fails part way when accepted
  MUST fail the album's lane (LIBRARY-MOVE-10), never finish it as done.
- LIBRARY-MOVE-20 (author, 2026-12-05): When this step is named by a
  lane's pending library rename (ARTIST-VARIANTS-12h), planning the album MUST also re-plan
  each pending rename against the current library and attach it to the proposed FileChangeSet
  (re-planned again on LIBRARY-MOVE-19 replans and before apply):
  1. the FileChangeSet card MUST show a yellow warning badge (`renames library · M folder(s)`)
     and a yellow warning alert listing the rename (`old → new`), affected library albums,
     collapsible folder moves (>5 collapsed), and memories to carry, with a yellow submit
     button (`"Move album & rename N library album(s)"` / `"Copy album & rename N library
     album(s)"`);
  2. if the album's own value for the variant field changed since `artist-variants` (e.g.
     edited at `album-kind` or `final-write`), the warning alert MUST say so and offer a
     `"Back to <variant_step>"` button so the reviewer can revise it before anything touches
     the library;
  3. any planning conflict or out-of-library problem on a rename target disables accepting the
     move, naming the album and reason;
  4. bulk `"Move all N"` / `"Copy all N"` on the stage MUST skip albums carrying a pending
     library rename and say how many were skipped, so library-renaming cards are always
     confirmed individually;
  5. accepting the FileChangeSet executes the album's move together with the library rename's
     tag ChangeSet, library folder moves, `preferred` spelling and `carry` memory writes as
     one journaled decision; undoing it reverts all of them as one unit (ARTIST-VARIANTS-12c,
     -12e).
- LIBRARY-MOVE-20a (author, 2026-12-06): When the album is already in place
  (planning yields no files and no conflicts) but a lane's pending library rename names this
  step (ARTIST-VARIANTS-12h), the step MUST NOT drop the rename. It proposes a **rename-only
  FileChangeSet** instead: no files, no field changes, only the re-planned `variant_renames`:
  1. the card, the review rules and the replan (LIBRARY-MOVE-19) behave as in LIBRARY-MOVE-20
     items 1-4, except that the submit button reads `"Rename N library album(s)"` and the
     album has no file table, because nothing moves;
  2. accepting it executes the rename exactly as item 5 does, under one journal entry that
     undo reverts as one unit; the album's own files and tags are not touched;
  3. if the pending rename plans to nothing (no affected albums, no folder moves, no
     memories to carry), the step MUST log "already in place" and propose nothing; a waiting
     rename-only FileChangeSet that replans to nothing stays in review and refuses to
     accept, saying "nothing left to move or rename";
  4. `apply: auto` applies it at once, as for a move; a rename problem fails the lane as in
     item 3.

  (Amended 2026-12-22, F-EDITION-RENAMES EDITION-RENAMES-7: the FileChangeSet also carries
  `edition_renames`, the library copies an applied Edition review named this step for. Each
  is planned again from the current library with its new title and lists its old and new
  title and folder, and `problems` naming the copy: a changed title, a new folder another
  copy or this album also gets, files outside the library folder, an unfinished lane, or a
  move conflict. Items 1, 3, 4 and 5 and the rename-only case apply to them, with these
  differences. They are never applied on their own: `apply: auto` still holds the card for
  review. On accept, each copy's title ChangeSet and then its folder move are applied
  *before* the album's own move, because the album often goes into the folder a copy is
  leaving. That's why the album's plan ignores "already exists" conflicts for a folder a
  copy moves out of, and the album's move is planned again after the copies have moved.
  The card says so, because that plan can differ from the one it shows: with beets'
  `%aunique{}` an album shown "already in place" can still move once the titles differ. If
  a copy's rename stops part way, or the album's move then changes nothing, the copies'
  renames are undone at once and wait for the next accept. A partial album move undoes
  together with the copies' renames as one unit. A move-conflict retry is the review, so it
  runs them the same way.)

## Interfaces
```python
class FileEffect(BaseModel):          # C-CHANGESET `files` change kind
    target: TargetRef                 # item, or album for its art file
    kind: Literal["item", "art", "artifact"]
    src: str                          # absolute path
    dst: str
    mode: Literal["move", "copy"]
    size: int
    sha256: str
    state: Literal["planned", "copied", "done", "skipped"] = "planned"

class LibraryBackend(Protocol):       # capability "move" (C-BACKEND amendment)
    def plan_moves(self, selection: Selection, *, mode: FileMode,
                   formats: Sequence[PathFormat] | None, directory: Path | None,
                   artifacts: Sequence[ArtifactRule]) -> list[MovePlan]: ...  # reads only
    def copy_file(self, effect: FileEffect) -> FileEffect: ...      # planned -> copied (or done)
    def remove_source(self, effect: FileEffect) -> FileEffect: ...  # copied -> done, dst verified
    def set_paths(self, effects: Sequence[FileEffect]) -> None: ... # library path update only
    def file_sha256(self, path: str) -> str | None: ...
    def file_stat(self, path: str) -> tuple[int, str] | None: ...   # size, sha256 (LIBRARY-MOVE-15)
    def reconcile_file(self, effect: FileEffect) -> FileEffect: ... # recovery, removes temp files

class MovePlan(BaseModel):            # one album
    album: TargetRef; label: str; src_dir: str; dst_dir: str
    files: list[FileEffect]; conflicts: list[str]   # LIBRARY-MOVE-5; empty = can move

class ChangeSet:                      # C-CHANGESET amendment
    files: list[FileEffect] = []      # accepted or rejected as a whole
    stamp: Stamp | None = None        # the stamp field change gets the apply date

class PathFormat(BaseModel):
    query: str                        # beets query, or "default"
    format: str                       # beets path format
```

Workflow YAML:
```yaml
- id: into-library
  uses: library.move
  with:
    mode: copy
    directory: "{{ vars.library }}"
```

## Examples
The author's foobar2000 pattern (2026-11-18), for the profile's beets config:

Regular albums are sorted by original year inside the artist folder; splits, collaborations,
compilations and soundtracks put the year after the album name (author, 2026-11-18).
Collaborations, compilations and splits file under leading-dot plural folders using U+1427
`ᐧ` (`ᐧCollaborations/`, `ᐧCompilations/`, `ᐧSplits/`) so they sort together in the library
without being hidden dotfiles or stripped by beets' leading-period replace rule (author,
2026-12-05). Proposed beets `paths:` (needs the `the` plugin and the `ifgreater` and `unpad`
template functions, C-TEMPLATE-FUNCTIONS; `albumkind` is the flexible attribute the
classification rules set):

```yaml
plugins: [the]
the: { a: no, format: "{0}, {1}" }
paths:
  "albumkind:collab": "ᐧCollaborations/$album%if{$original_year, ($original_year)} [%if{%ifgreater{$bitdepth,16,1},24-bit }$format]/%ifgreater{$disctotal,1,Disc %unpad{$disc}/}$track. $title"
  "albumkind:compilation": "ᐧCompilations/$album%if{$original_year, ($original_year)} [%if{%ifgreater{$bitdepth,16,1},24-bit }$format]/%ifgreater{$disctotal,1,Disc %unpad{$disc}/}$track. $title"
  "albumkind:split": "ᐧSplits/$album%if{$original_year, ($original_year)} [%if{%ifgreater{$bitdepth,16,1},24-bit }$format]/%ifgreater{$disctotal,1,Disc %unpad{$disc}/}$track. $title"
  "albumkind:soundtrack": "%the{$albumartist}/$album%if{$original_year, ($original_year)} [%if{%ifgreater{$bitdepth,16,1},24-bit }$format]/%ifgreater{$disctotal,1,Disc %unpad{$disc}/}$track. $title"
  default: "%the{$albumartist}/%if{$original_year,($original_year) }$album [%if{%ifgreater{$bitdepth,16,1},24-bit }$format]/%ifgreater{$disctotal,1,Disc %unpad{$disc}/}$track. $title"
```

- `%the{}` changes folder names only; tags keep "The Beatles" (decision 2026-11-18).
- `$format` as beets reports it ("AAC", "ALAC" for M4A) is wanted (2026-11-18).
- 24-bit releases get "[24-bit FLAC]" in folder names only (B-046, 2026-11-18).

`albumartist=The Beatles, album=Abbey Road, original_year=1969, format=FLAC, bitdepth=16,
disctotal=1, track=1, title=Come Together` →
`Beatles, The/(1969) Abbey Road [FLAC]/01. Come Together.flac`.

The reference workflow's step:
```yaml
- id: into-library
  uses: library.move
  with:
    directory: "{{ vars.library }}"
    stamp: { field: date_added }        # checklist "DATE ADDED", the day it entered the library
    artifacts:
      - { match: ["*.jpg", "*.jpeg", "*.png", "*.gif", "*.webp", "*.tif", "*.tiff", "*.bmp"], to: Art }
      - "*"                             # everything else keeps its place
```

Album folder `cover.jpg` (beets art), `back.jpg`, `scans/cd.png`, `rip.log` → destination
`cover.jpg`, `Art/back.jpg`, `Art/cd.png`, `rip.log`.

## Extensibility
- Path formats, `replace:` rules and template functions come from the profile's beets config
  and `rifferr.template_functions` plugins; the step adds no path syntax of its own.
- Another backend (e.g. FilesBackend) implements the `move` capability; the engine-side apply,
  journal and undo stay fixed.

## Security & safety
- No trust needed: the step runs no user code. Destinations are confined to `directory`
  (LIBRARY-MOVE-5), which the static safety report lists.
- Never overwrites, never deletes without a verified copy, never follows a symlink out of
  `directory`.
- Paths are logged; file contents and secrets are not.

## Non-goals
- Deleting files (stays with `files.cleanup`).
- Per-file partial accept.
- Merging an album into an existing folder.
- Converting audio for devices (iPod sync).

## Open questions
Resolved 2026-11-18 (author): splits/comps put the year after the album, regular albums before
it; `$format` as is; 24-bit marked in folder names; artifacts always travel (user setting,
default all); `move` is the default and an existing destination album folder is a conflict;
DATE ADDED is the day the album moves into the library (`stamp`); regular albums read
"(1969) Abbey Road [FLAC]"; the checklist's "Splits/Collabs first" order is dropped; `albumkind`
with `split`, `collab`, `soundtrack`, `compilation` is accepted; artwork other than the album's
cover goes in an `Art` sub-folder (artifact rules).

1. "24-bit" currently means any bit depth above 16 (author: "probably"). Revisit if a 20-bit or
   32-bit float release should be labelled differently.
2. Resolved 2026-11-18 (author): match foobar2000 (`Disc 1/`). beets pads `$disc` in path
   formats, so the reference pattern uses the built-in `%unpad{$disc}` (TEMPLATE-FUNCTIONS-7).
3. Resolved 2026-11-18 (author): conflicts are review-queue items with retry (LIBRARY-MOVE-5a).

## Tasks
- [x] Re-plan a waiting move when its album changes; accepting a partial move fails the lane (LIBRARY-MOVE-19, B-097).
- [x] C-CHANGESET amendment: `files` change kind; narrow the file-operation non-goal to deletes.
- [x] C-JOURNAL amendment: file effects, per-file states, recovery, undo rules (LIBRARY-MOVE-7..15).
- [x] Per-album destination file tree on `FileChangeSetView` with collapsible levels (LIBRARY-MOVE-16a).
- [x] Collapsed-by-default combined destination file tree at the top of a `library.move` review stage with depth-cycle button and jump-to-card links (LIBRARY-MOVE-16b).
- [x] Execute deferred artist-variant library renames at `library.move` with yellow warnings, spelling-change detection + Back button, bulk-move exclusion, and unified undo (LIBRARY-MOVE-20).
- [x] Rename-only FileChangeSet when the album is already in place but a pending library rename names this step (LIBRARY-MOVE-20a).
- [x] C-BACKEND amendment: `move` capability; contract tests for `Item.destination()` with path
  formats, `replace:`, the `the` plugin and Rifferr template functions.
- [x] FakeBackend `move` capability on an in-memory filesystem.
- [x] Step, apply path, recovery, undo; tests per behavior ID.
- [x] Move conflicts in the review queue (LIBRARY-MOVE-5a): engine, worker retry job, API, UI.
- [x] LIBRARY-MOVE-6a: safety report notes `copyartifacts`/`copyartifacts3` in the profile's beets config.
- [x] LIBRARY-MOVE-15: "force" for changed files (engine, undo routes, run page control).
- [x] Review queue: FileChangeSet view (LIBRARY-MOVE-16) and Playwright test.
- [x] `examples/workflows/foobar-style.yaml` and `docs/coverage.md` rows 5, 13, 15, 17, 18, 19.
