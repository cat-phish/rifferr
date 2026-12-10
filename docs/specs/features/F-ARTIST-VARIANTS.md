# F-ARTIST-VARIANTS: Catch variant spellings of an artist
Status: Implemented
Milestone: M5

## Context

The author's library holds "Merle Haggard and The Strangers", "Merle Haggard And The
Strangers" and "Merle Haggard & The Strangers" as three artists: three folders, a split
discography, three genre-bucket memories (author, 2026-12-04). Sources (MusicBrainz, Discogs,
file tags) and earlier hand edits disagree on joiners, case, articles, punctuation and accents,
and sometimes have plain typos. Nothing in a workflow today notices that an incoming album's
artist is another spelling of one already in the library.

This spec adds a general capability: a spelling key built from configured rules, a cached
index of the library's artist values, an album fact that says "this artist has another
spelling", and a `tags.choose` option source that offers the other spellings. Every variant
goes to human review (non-negotiable 6: only that album's lane waits, a notification is sent).
Nothing about which variants count is built in except case and Unicode normalization
(non-negotiable 1); the reference rules live in `examples/rules/artist-variants.yaml`.

Related: artist-name rules and `rf_joined_albumartist` (C-ALBUM-FACTS ALBUM-FACTS-7 .. -8a),
`tags.choose` (S-TAGS-CHOOSE), `remember` (F-CHOICE-MEMORY), `match_key` and `Lookalikes`
(C-AI-CORE AI-CORE-13), ChangeSets over several albums (C-CHANGESET CHANGESET-1).

Author decisions (2026-12-04): the reviewer may fix the incoming album *or* rename the
library's albums to the incoming spelling; both "different artists" pairs and preferred
spellings are remembered, but a variant always still goes to review; fuzzy (typo) matching is
included, against a cached index rather than a library scan per album.

### Variant classes the rules should be able to express
1. Case ("And" / "and") — built in.
2. Joiner groups: `&`, `and`, `+`, `'n'`, `n'`, `et`, `und`, `y`.
3. Leading article: "The Strangers" / "Strangers".
4. Punctuation: "R.E.M." / "REM", "Guns N' Roses" / "Guns N Roses".
5. Lookalike characters: apostrophes, quotes, hyphens and dashes, and the path-character
   lookalikes (／ ꞉ ？).
6. Diacritics: "Beyoncé" / "Beyonce", "Mötley Crüe" / "Motley Crue".
7. Whitespace: doubled or non-breaking spaces, "AC/DC" / "AC / DC" — built in for runs of
   spaces; around characters via `strip`/`equivalent`.
8. Credit words: "with" / "featuring" / "feat." / "ft." / "vs" / "vs." / "x".
9. Number words: "3" / "Three".
10. Name order: "Haggard, Merle" (matched through beets' `albumartist_sort` / `artist_sort`).
11. Typos and transliterations: "Merle Hagard", "Tchaikovsky" / "Chaikovsky" — fuzzy.
12. Same MusicBrainz artist ID with different text — no rules needed.

## Behavior

### Rules and key
- ARTIST-VARIANTS-1: A profile MAY set `rifferr.artist_variants: <file>` in the beets config
  (relative to the profile's `rules/` folder, same path rules as `rifferr.artist_names`). With
  none set, the fact (ARTIST-VARIANTS-8) is always `0` and the option source
  (ARTIST-VARIANTS-10) offers nothing; `validate --profile` and the worker log say so once.
- ARTIST-VARIANTS-2: The spelling key of a value MUST be computed in this order: `match_key`
  (NFKC, case folding, runs of whitespace; C-AI-CORE AI-CORE-13) with the rules file's
  `lookalikes` groups (the AI lookalikes format; amended while implementing, 2026-12-04:
  the backend can't see the profile's AI settings);
  when `fold_accents: true`, combining marks removed after NFKD; each `equivalent` group's
  texts replaced by the group's first entry (matched as whole words when the entry starts or
  ends with a letter or digit, as plain text otherwise); each `strip` character removed; each
  `ignore_leading` text removed from the start; whitespace collapsed and trimmed again.
- ARTIST-VARIANTS-3: The key MUST be idempotent (`key(key(v)) == key(v)`) for every rules
  file; a rules file whose groups would break this (an entry containing another group's
  entry so the result depends on order) MUST be a validation error naming both entries.
- ARTIST-VARIANTS-4: `fields` lists the album and item fields compared (default
  `[albumartist]`). Multi-valued fields (`albumartists`, `artists`) MUST be compared entry by
  entry. An entry that is one of the artist-name rules' `names` (ALBUM-FACTS-7) is still
  compared; known names only stop joiner splitting, not variant checks.
- ARTIST-VARIANTS-4a (author, 2026-12-05): The rules file MAY set `ignore: [<name>, …]` for
  values that are never artist names (for example bucket labels such as `Collaboration`,
  `Collaborations`, `Split`, `Soundtrack`, `Compilation`, `Various Artists`), matched
  ignoring case, NFKC compatibility normalization and outer spaces. Ignored values MUST NOT
  enter the index or match as variants; other fields on the same album (such as each artist
  in multi-valued `albumartists`) are still compared and fixed in place.

### Matching
- ARTIST-VARIANTS-5: Two different values are *variants* when any of these holds: (a) equal
  spelling keys; (b) both have the same non-empty MusicBrainz artist ID for that field
  (`mb_albumartistid`, `mb_artistid`, or the matching entry of `mb_albumartistids` /
  `mb_artistids`); (c) the keys of their sort fields are equal (`albumartist_sort`,
  `artist_sort`), when both are set; (d) a fuzzy match (ARTIST-VARIANTS-6). Values that are
  equal as text are never variants of each other.
- ARTIST-VARIANTS-6: With `fuzzy: {threshold, min_length}` set, two keys at least
  `min_length` characters long MUST be variants when their similarity ratio (stdlib
  `difflib.SequenceMatcher.ratio`) is at least `threshold`. Only index entries sharing the
  first word of the key, or whose key length is within 20 % of it, are scored. No `fuzzy`
  means no fuzzy matching. Each found variant records how it matched (`key`, `mbid`, `sort`,
  `fuzzy` with the ratio) for the review card.
- ARTIST-VARIANTS-5a (author, 2026-12-05): beets keeps only the first credited artist's ID in
  `mb_albumartistid` / `mb_artistid`. A single value whose full credit list
  (`mb_albumartistids` / `mb_artistids`, or `albumartists` / `artists`) has more than one
  entry ("Merle Haggard & George Jones", or a kind label such as "Collaboration") MUST NOT
  match by MusicBrainz ID (5b). On a multi-valued field (`albumartists` / `artists`),
  positional MusicBrainz IDs and sort names MUST be paired only when their list has the same
  length as the values list.
- ARTIST-VARIANTS-5b (author, 2026-12-05): An index entry MUST match by MusicBrainz artist
  ID (5b) only when no album holding that spelling had a multi-artist credit stripped by 5a,
  every album holding it with an ID agrees on the same single ID, and strictly more than half
  of the albums holding that spelling carry that ID. The same single-value majority rule
  applies to sort-name matching (5c); an entry's offered library sort name is set only when
  all its sort values share one sort key.
- ARTIST-VARIANTS-7: A pair remembered as different (ARTIST-VARIANTS-13) MUST NOT be a
  variant, in either order, compared by spelling key.

### Index and fact
- ARTIST-VARIANTS-8: The backend MUST provide the album fact `rf_artist_variant`: `1` when
  any configured field value of the album has a variant among the library's values or the
  album's own values (another track's `artist`, the album's `albumartist`), else `0`. Albums
  already in the library count only other albums' values. `FakeBackend` MUST compute the same
  (ALBUM-FACTS-6).
- ARTIST-VARIANTS-9: The beets backend MUST keep a per-worker index of the library's distinct
  values of the configured fields, each with its album count, MusicBrainz IDs, sort value and
  spelling key, read in one query. It MUST be reused while both the library database file's
  `(mtime, size)` and the backend's change counter (bumped by every ChangeSet apply and undo
  and every `beets.command` run) are unchanged, and rebuilt in full otherwise. A rules-file
  change MUST rebuild the keys. Looking up one album MUST NOT read the library when the index
  is current.

### Review
- ARTIST-VARIANTS-10: A `tags.choose` step MAY set `options_from_variants: <field>` (one of
  the configured `fields`). For an album with variants it MUST offer, in this order:
  1. "Use <spelling>" for each library spelling, marked with its album count and how it
     matched, setting the field (and the matching sort field when the library spelling has
     one) on this album;
  2. "Keep <album's spelling>, rename N albums" for each library spelling, proposing one
     ChangeSet whose targets are this album (if needed) and every library album holding that
     spelling (CHANGESET-1), setting the field (and the sort field when it is a plain
     variant of the old sort value) to the album's spelling;
  3. "Different artists", which changes nothing and remembers the pairs
     (ARTIST-VARIANTS-13);
  4. `custom` when the step sets it.
  Within-album variants (track `artist` values that are variants of each other or of the
  album artist) are offered as "Use <spelling> on all tracks".
- ARTIST-VARIANTS-11: An album with `rf_artist_variant:1` MUST always get a review from a
  step with `options_from_variants`: `when_single: auto` and `when_none: skip` MUST NOT apply
  to it, and the step's validation MUST reject them with `options_from_variants`.
  `rf_artist_variant:0` albums continue their lane with no review.
- ARTIST-VARIANTS-12: The rename option's ChangeSet MUST go through the engine like any other
  (journal first, CHANGESET-10), list every target album on the review card before it is
  chosen (count, and the first 10 by album name), and undo as one unit (F-UNDO-STEP). A
  library album changed by another run since the card was made MUST conflict, not be
  overwritten (CHANGESET conflict rules).
- ARTIST-VARIANTS-12a (author, 2026-12-04): The rename option MUST also move the renamed
  library albums' folders, so tags and folders change together and the split folders merge.
  It applies only to albums already in the library; the album under review is not moved here
  (the workflow's own `library.move` step places it later). The step MUST set
  `move_with: <step id>`, naming a `library.move` step of the same workflow whose `paths`,
  `directory`, `artifacts` and `mode` are used (validation error when missing or not a
  `library.move` step). Moves are planned and applied by S-LIBRARY-MOVE (LIBRARY-MOVE-3 ..
  -11): the tag ChangeSet first, then one FileChangeSet per moved album, all from the same
  decision.
- ARTIST-VARIANTS-12b: Before the rename option is chosen, the card MUST show how many albums
  and folders would move and each old → new folder (as LIBRARY-MOVE-16). A planning conflict
  (LIBRARY-MOVE-5) on any target MUST disable the option, naming the album and the reason.
  An old artist folder left empty is removed (LIBRARY-MOVE-11).
- ARTIST-VARIANTS-12c: Undoing the decision MUST move the files back (LIBRARY-MOVE-13 .. -15),
  then revert the tags, as one unit; a refused file undo (changed file) leaves the tags
  changed and reports it, as F-UNDO-STEP does.
- ARTIST-VARIANTS-12d (author, 2026-12-04): Every library album is expected inside the
  library `directory`. A rename target whose files lie outside it MUST disable the rename
  option, naming the album ("outside the library folder"); it is never moved in or retagged
  alone. *Amended (author, 2026-12-05):* except an album with an unfinished lane in any
  run of the profile (still in the pipeline, e.g. in a staging folder): it is retagged
  only, never moved; its own `library.move` step files it later.
- ARTIST-VARIANTS-12f (author, 2026-12-05): A spelling decision ("Use", "Keep … rename")
  MUST change the spelling in every album field the rules compare (`albumartist` and each
  `albumartists` entry), and only where that exact spelling stands: a field holding other
  text (a kind label such as "Collaboration" set by an album-kind step) is never changed.
  The sort field changes only with its own field. Only albums holding the old spelling in an
  album field are counted, listed, and retagged by a rename option (albums matching only on a
  track `artist` are excluded), and only albums whose step field holds the old spelling get
  folder moves planned, checked, or executed. The index and the matching are per profile
  (each profile has its own library database and worker), so albums of another profile (e.g.
  the author's `listen` profile, which Navidrome also shows) are never compared or renamed.
- ARTIST-VARIANTS-12e (author, 2026-12-04): A decision that changes a spelling ("Use",
  "Keep … rename", or a custom value) MUST carry what the profile remembers under the old
  spelling over to the new one, so memories don't stay behind:
  1. every `remember` file (CHOICE-MEMORY-3) of a `tags.choose` step in the same workflow
     whose `by` field is the changed field: the old value's counts are added to the new
     value's and the old entry removed (matched ignoring case, CHOICE-MEMORY-6);
  2. the artist-name rules' `names` (ALBUM-FACTS-7): an entry equal to the old spelling
     (ignoring case and outer spaces) is replaced by the new spelling;
  3. this spec's own memory: `different` pairs naming the old spelling are rewritten.
  Each carried entry is listed on the review card before the choice ("also moves: genre
  bucket memory, 3 decisions; known name") and in the decision's `learned` line. The writes
  are journaled with the decision and undoing it puts every entry back exactly. A file that
  can't be written is reported in the run log; the decision itself stands.
- ARTIST-VARIANTS-12g (author, 2026-12-05): Because a "Keep …
  rename" option modifies existing library albums rather than only the incoming album, the
  review card (both individual and grouped by `group_by`) MUST flag it visibly:
  1. every `rename` option carries a warning badge next to its label (e.g. "renames library"
     or the number of library folders moved);
  2. when a `rename` option is selected, the card shows a warning alert above the action
     buttons stating how many existing library albums will be retagged and how many folders
     will move, and the submit button uses warning styling with an explicit label ("Rename N
     library album(s)" / "Queue rename of N library album(s) at <move_with>");
  3. when a `rename` option has more than 5 folder moves, the card shows the first 5 and
     collapses the rest behind a "Show all N folder moves" toggle so the card stays usable
     while still letting the reviewer inspect every move (ARTIST-VARIANTS-12b).
  On a grouped card, variant details (affected albums, collapsible moves, carried memories,
  and move problems) are shown under each option and any option with `move_problems` is
  disabled.
- ARTIST-VARIANTS-12h (author, 2026-12-05): Choosing a "Keep …,
  rename N album(s)" option MUST NOT modify existing library albums, library folders, or
  memory files during the `artist-variants` step. Instead, it queues a **pending library
  rename** attached to the lane and its `move_with` step (e.g. `final-move`), executed only
  when that album's move is accepted (LIBRARY-MOVE-20):
  1. on the `artist-variants` card, selecting a `rename` option explains that the rename will
     run when accepted at `<move_with>`, with submit label `"Queue rename of N library
     album(s) at <move_with>"`;
  2. while another open lane in the same profile already holds a pending rename `old → new`,
     subsequent `artist-variants` cards MUST treat `old` as already queued to become `new`
     (neither re-asking nor re-queuing the same rename), and execution at `move_with` is
     idempotent if a target album was already renamed;
  3. while a lane holds a pending rename `old → new`, downstream steps in the same run read
     `old`'s memories as a read-only fallback without mutating files yet: `tags.choose` with
     `remember` merges `old`'s and `new`'s counts in memory (so `genre-bucket` still
     preselects the artist's remembered genre), and `rf_known_albumartist` treats `new` as
     known when `old` is in `artist-names.yaml` (so `album-kind` doesn't re-ask);
  4. rejecting or cancelling the lane before `move_with`, or sending it back to or past
     `artist-variants`, drops the pending rename with nothing in the library or memory files
     touched;
  5. deciding an `artist-variants` card MUST also live-refresh other unclaimed pending
     `artist-variants` cards in the same profile: `"Use"` updates `preferred` preselection,
     `"Keep … rename"` and `"Different artists"` drop options/pairs already resolved by that
     decision, and any waiting card left with no remaining variant options is automatically
     skipped/released so its lane advances without asking again.

### Memory
- ARTIST-VARIANTS-13: The rules file MAY name a memory file (`memory: <file>`, a plain file
  name next to the rules file; amended while implementing, 2026-12-04, so the backend that
  computes the fact can read the `different` pairs). Choosing "Different artists" MUST append each offered pair to `different:`;
  choosing a "Use" or "Keep … rename" option MUST set `preferred: {<spelling key>: <chosen
  spelling>}`. *Amended (author, 2026-12-05):* the card lists the "Different artists"
  pairs with a checkbox each, all ticked; only the ticked pairs are remembered (the decision's
  `different`, each an offered pair, at least one), so a real spelling difference on the
  same card is still caught later. Writes round-trip with ruamel.yaml (comments and order kept), are journaled
  like `learn` writes, and undoing the decision takes them back.
- ARTIST-VARIANTS-14: When a review is created for a variant whose key has a `preferred`
  spelling, the option producing that spelling MUST be the suggestion (preselected), marked
  "remembered". It is only preselected: the review still waits for a person
  (ARTIST-VARIANTS-11). A preferred spelling that no option produces is offered as a custom
  value.
- ARTIST-VARIANTS-14a (author, 2026-12-05): When no `preferred`
  spelling in memory applies (ARTIST-VARIANTS-14 always takes precedence), the step MUST
  preselect a `"Use <spelling>"` option (marked "suggested", not "remembered") if and only
  if:
  1. there is exactly one library `"Use"` option on the card (unambiguous: competing library
     spellings leave nothing preselected);
  2. it matched by spelling rules (`matched_by == "key"`, never `fuzzy`, `mbid` or `sort`);
  3. at least one album holding that spelling has its files inside the library folder
     (`move_settings.directory`, else `backend.library_dirs()`), so albums only sitting in
     staging do not count as an established library spelling.
  A `rename` option MUST NOT be preselected by this fallback. As with ARTIST-VARIANTS-14, it
  is only preselected: the review still waits for a person (ARTIST-VARIANTS-11).
- ARTIST-VARIANTS-15: The Rules page MUST have an "Artist variants" section listing
  `different` pairs and `preferred` spellings with a remove button each, writing through the
  profile's worker like the known artist names (ALBUM-FACTS-7a).

### Events and tests
- ARTIST-VARIANTS-16: The index rebuild MUST be logged with the value count and duration
  (amended while implementing, 2026-12-04: the worker log, not a `library.artist_index.rebuilt`
  event, since nothing subscribes to it; backends expose no event channel), and a review created by ARTIST-VARIANTS-11 MUST notify like any other
  review.
- ARTIST-VARIANTS-17: A Playwright test MUST cover: a library album "Merle Haggard & The
  Strangers", an import of "Merle Haggard and The Strangers", choosing "Use", undoing; and
  choosing "Keep … rename" and seeing the library album renamed.

## Interfaces

Rules file (`rules/artist-variants.yaml`):
```yaml
fields: [albumartist, albumartists, artist]
fold_accents: true
equivalent:
  - [" & ", " and ", " + ", " 'n' ", " n' "]
  - [" feat. ", " featuring ", " ft. "]
  - [" vs. ", " vs "]
strip: [".", "'", ","]
ignore_leading: ["the "]
ignore: [Collaboration, Collaborations, Split, Soundtrack, Compilation, Various Artists]
fuzzy: { threshold: 0.92, min_length: 6 }
memory: artist-variants-memory.yaml
```

Memory file:
```yaml
different:
  - [Hank Williams, Hank Williams Jr.]
preferred:
  merle haggard & the strangers: Merle Haggard & The Strangers
```

`tags.choose` (S-TAGS-CHOOSE interfaces): `options_from_variants: str | None = None`.

Backend (`LibraryBackend`, C-BACKEND): `artist_variants(album_id | snapshot, field) ->
list[ArtistVariant]` where `ArtistVariant = {value, albums: int, matched_by: key|mbid|sort|fuzzy,
ratio: float | None, album_ids: list[str]}`; `different` pairs filtered out.

API: `GET/DELETE /api/profiles/{p}/artist-variants/memory` (`{file, different, preferred,
writable}`; DELETE `{different: [a, b]}` or `{preferred: key}`).

## Examples

Library: "Merle Haggard & The Strangers" (3 albums). Import: "Merle Haggard and The
Strangers". Keys: both `merle haggard & the strangers` → `rf_artist_variant:1`; card offers
"Use Merle Haggard & The Strangers (3 albums, same key)", "Keep Merle Haggard and The
Strangers, rename 3 albums", "Different artists".

Library: "Merle Haggard". Import: "Merle Hagard". Keys differ; fuzzy ratio 0.96 ≥ 0.92 →
variant, card shows "fuzzy 0.96".

Library: "Hank Williams". Import: "Hank Williams Jr.". Fuzzy ratio 0.89 < 0.92 → not a
variant. With threshold 0.85 it is; "Different artists" remembers the pair and later imports
skip the review.

```yaml
# examples/workflows/main.yaml, after artist-names
- id: artist-variants
  type: tags.choose
  with:
    query: "rf_artist_variant:1"
    options_from_variants: albumartist
    show: [albumartist, albumartist_sort, mb_albumartistid]
    move_with: final-move
```

## Extensibility
The rules file is the whole policy. A plugin MAY register another matcher (entry point
`rifferr.artist_matchers`, receiving two index entries and returning a match or none) for
e.g. transliteration; the built-in key/MB ID/sort/fuzzy matchers use the same entry point.
Fixed: always reviewed, ChangeSets only, the index is read-only.

## Security & safety
- Rules and memory paths stay under `rules/` (same checks as `options_from`).
- The rename option changes other albums: the card lists them before the choice, it never
  auto-applies, and undo restores every target.
- Fuzzy scoring is bounded by blocking (ARTIST-VARIANTS-6); a rules file can't make it
  quadratic over the library per album.

## Non-goals
- Merging artists in MusicBrainz or editing beets' sort-name logic.
- Album-title or track-title variants (could reuse the key later; see BACKLOG).
- A library-wide "find all existing variants" maintenance run (B-093 pattern; later).
- New dependencies (`rapidfuzz`, MIT, only if profiling shows `difflib` too slow — ask first).

## Open questions
- Default fuzzy threshold and blocking rule: 0.92 and "first word or ±20 % length" are
  guesses; to be tuned on the author's library.
- Should a same-text value with *different* MusicBrainz artist IDs (two artists sharing a
  name) also be flagged for review?
- ~~Should "Keep … rename" also move the library albums' folders?~~ Yes, library albums
  only (author, 2026-12-04; ARTIST-VARIANTS-12a .. -12c).
- ~~Albums whose files sit outside the library `directory`?~~ None should exist (author,
  2026-12-04): ARTIST-VARIANTS-12d.
- Should within-album track `artist` variants be a separate step/field, or stay in this one
  as ARTIST-VARIANTS-10's last option?

## Tasks
- [x] Key and rules model (`core/artist_variants.py`), validation, Hypothesis idempotence test
- [x] Beets index with cache invalidation; FakeBackend equivalent; `rf_artist_variant` fact
- [x] Fuzzy matcher with blocking
- [x] `tags.choose` `options_from_variants`, rename ChangeSet, forced review
- [x] Rename moves library folders via `move_with`; move preview on the card; undo moves back
- [x] Memory file writes, undo, Rules page section, API routes
- [x] Carry remember entries, known names and different pairs to the new spelling (ARTIST-VARIANTS-12e)
- [x] Regenerate schemas and TS client
- [x] `examples/profiles/main/beets/artist-variants.yaml`, `main.yaml` step, `docs/coverage.md`
  (not `listen.yaml`: an always-review step would stop its unattended trial imports; B-177)
- [x] Playwright test (ARTIST-VARIANTS-17)
- [x] Review card warning badge, selection alert, submit button label and collapsible moves for `rename` options (ARTIST-VARIANTS-12g)
- [x] Fallback preselection of a single unambiguous `key`-matched library spelling when no `preferred` memory applies (ARTIST-VARIANTS-14a)
- [x] Defer library renames (tags, folders, memory carries) to `move_with` with pending-rename deduplication and read-only downstream memory/known-name lookup (ARTIST-VARIANTS-12h)
