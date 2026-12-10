# F-IMPORT-EXTRAS: Import a close match with files the release doesn't list
Status: Implemented
Milestone: M5

## Context
A folder often matches a release closely except for one or two files the release doesn't
list (a bonus track, a hidden track, a different edition's extra). beets then shows them as
"unmatched files" (`AlbumMatch.extra_items`). The author used **Import as-is** for such
folders, losing the release's year, label, catalog number, IDs and track titles for every
track that did match (author, 2026-12-03, e.g. "Blitz - Punk Singles & Rarities 1980-83":
27 tracks matched, 2 files unmatched).

Found while implementing (contract test, 2026-12-03): beets 2.14 imports only the
matched files of an album applied with a match (`ImportTask.imported_items` returns
`AlbumMatch.items`); the files the release doesn't list are left out of the library
entirely. With in-place imports and `library.move` carrying every file of the folder,
they then travelled with the album as loose files beets didn't know about. So Rifferr
must add them to the album itself, and also:
- give them track numbers that fit the release (their own may collide or leave gaps);
- mark them as not on the release;
- tell the reviewer, before importing, what will happen to them.

This spec adds exactly that. Missing tracks (on the release, no file) need nothing: they
are only shown, as today.

Architecture: §5 (ChangeSets), §8 (backend: only `backends.beets` touches beets), F-IMPORT-UI.

## Behavior
- IMPORT-EXTRAS-1: After beets imports an album applied with a match, the beets backend
  MUST add that match's `extra_items` to the album, in the same import, with the album's
  inheritable fields (`Album.item_keys`: album, albumartist, year, label, catalognum,
  mb_albumid, country, media, …), the import's file operation (beets' `move`/`copy`/`link`
  settings) and, when the import writes, written to the files. Contract tests pin that the
  extras then belong to the album with those fields.
- IMPORT-EXTRAS-1a (added 2026-12-04): When an extra file is already in
  the library (the same path, e.g. the folder is imported again), the backend MUST replace
  its old library item, as beets replaces the matched files' items
  (`ImportTask.replaced_items`, `remove_replaced`): the old item is removed from the library
  (never the file) before the extra is added, and an old album left with no items is
  removed. The library MUST end with one item per file. Why: re-importing the "Blitz - The
  Albums" folders left the extras' old items on the old albums, so two items pointed at the
  same file and an album of only the extras stayed behind (author, 2026-12-04: albums 10252,
  10254). Contract test: import the same folder twice with the same match.
- IMPORT-EXTRAS-2: After **Import this match** (or an automatic strong match) imports an
  album that had unmatched files, the import step MUST renumber those files after the last
  track of the release: in beets' order for `extra_items` (disc, track, title), they get
  `track` = last matched track number + 1, + 2, …, on the last disc of the release
  (`disc` = that disc). Every track on that disc (matched and unmatched) gets `tracktotal`
  = the number of files imported on it, so players show "28 of 29", not "28 of 27"
  (author, 2026-12-03). The matched tracks keep the release's numbers. Titles, artists and lengths of the
  unmatched files stay as they are.
- IMPORT-EXTRAS-3: The same step MUST set the flexible attribute `not_on_release: "1"` on
  each unmatched file, so later steps and queries can find them (`not_on_release:1`). Not
  `rf_`: those names are computed album facts (ALBUM-FACTS-5).
- IMPORT-EXTRAS-4: IMPORT-EXTRAS-2 and -3 MUST be one ChangeSet applied by the engine with
  the import (journaled before anything changes; undone with the import, DASHBOARD-7), not a
  side write. It needs no review of its own: the reviewer chose the match.
- IMPORT-EXTRAS-5: The import decision card (IMPORT-UI-15) MUST say what will happen to
  unmatched files under the selected candidate, in place of the bare "Unmatched files" warning:
  "2 files aren't on this release: imported as tracks 28–29 with this release's album
  tags", listing each file with its new number. The card MUST still say when the
  selected candidate has missing tracks.
- IMPORT-EXTRAS-6: The final review (REVIEW-13 `final-write`) and the move's review
  (LIBRARY-MOVE-18) MUST mark tracks with `not_on_release` ("not on the release") in
  their track list.
- IMPORT-EXTRAS-7: **Import as-is** and singletons are unchanged.

## Interfaces
- Flexible attribute `not_on_release` (int 0/1) on items.
- `ImportCandidate` gains `extras_as: list[{item: str, disc: int | None, track: int}]`:
  the numbers IMPORT-EXTRAS-2 will give, so the card (IMPORT-EXTRAS-5) shows them without
  recomputing.
- `StepContext.propose(..., apply_now=True)`: apply at once whatever the step's `apply`
  policy (IMPORT-EXTRAS-4); never for AI proposals.
- No new routes.

## Examples
"Punk Singles & Rarities 1980-83", MusicBrainz release with 27 tracks on one disc; folder
has 29 files, `28 - Suffragette City (As Rose of Victory).flac` and `29 - Overdrive (As Rose
of Victory).flac` unmatched. Import this match:
- tracks 1–27 get the release's titles and numbers; all 29 get album "Punk Singles &
  Rarities 1980-83", year 2001, label "Captain Oi!", catalog number "AHOY CD 161";
- all 29 get `tracktotal` 29; the two extras become tracks 28 and 29, `not_on_release: "1"`, titles unchanged.

A folder whose extra file is numbered `05` while the release's track 5 matched another file:
the extra becomes track 28, not a second track 5.

## Extensibility
- Another backend implements the same outcome in its own import.
- A workflow can act on `not_on_release:1` (e.g. a `tags.choose` asking whether to keep
  them).

## Security & safety
- Only tags change; no file is moved or deleted beyond what the import already does.

## Non-goals
- Matching unmatched files to a different release.
- Choosing per file whether to import it (dropping a file from the import).
- Changing beets' matching or its distance (an extra file still lowers the similarity).

## Open questions
1. ~~`tracktotal`: the release's count or the files'?~~ The files' count on the disc
   (author, 2026-12-03; IMPORT-EXTRAS-2).
2. ~~Multi-disc: extras on the last disc or a new one?~~ The last disc (author, 2026-12-03).

## Tasks
- [x] Contract tests: extra items join the album with the release's album fields (IMPORT-EXTRAS-1).
- [x] Backend: renumber and mark extras as one ChangeSet with the import; `extras_as` on candidates.
- [x] Import decision card text; "not on the release" in final-write and move reviews.
- [x] Regenerate schemas and the TS client; tests per behavior.
- [x] Re-import replaces the extras' old items; contract test importing the same folder twice (IMPORT-EXTRAS-1a).
