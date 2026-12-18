# F-REVIEW-POLISH: Review-card readability, opt-in grouping, multi-list search links, and final-write polish
Status: Implemented
Milestone: M5

## Context
Architecture §2a (review queue), §3 (`review` and `tags.choose` steps), and §6 (cover art).

Real-library testing of `examples/workflows/main.yaml` (author, 2026-12-15) surfaced seven
small usability gaps across choice review cards (`tags.choose`, S-TAGS-CHOOSE,
F-CHOICE-GROUPS, F-SEARCH-LINKS) and the `final-write` review gate (`review` with
`edit: true`, S-REVIEW, F-COVER-PICKER):

1. **B-198 (opt-in `group_by`):** `TagsChooseParams.group_by` defaults to `albumartist`,
   so the "Group by albumartist" switch shows on every choice step with two or more cards
   (`album-kind`, `vinyl`, `dates-missing`, …) where grouping by artist is unhelpful.
2. **B-199 (multiple `search_links` lists):** `tags.choose` `with.search_links` accepts
   only one list name, so a card cannot show both artist and release links side by side.
3. **B-200 (highlighted matched facts on choice cards):** On steps like `vinyl`, the
   card's `show` table lists several facts (`rf_vinyl_log`, `rf_vinyl_txt`, `rf_vinyl_nfo`,
   …) with wide spacing and no row lines, making it hard to spot which fact triggered the
   suggestion.
4. **B-202 (blurry cover preview):** `AlbumCheck` displays a 300×300 px cover preview using
   `thumb=1`, which the server scales down to 128 px (`_make_thumb`), making sharp covers
   look blurry until expanded.
5. **B-203 (inconsistent grouping on `final-write`):** Some albums on `final-write` appear
   grouped inside one card while others appear as separate cards. Root cause: `ReviewStep`
   opens one gate per run pass, so a run that imported a multi-album artist folder bundles
   those albums into one `GateCard`, whereas single-album runs (or albums arriving in
   separate passes) each get their own card.
6. **B-204 (track list layout on `final-write`):** The `final-write` card hides the track
   list unless item fields changed or "All fields" is toggled, and stacks tracks below the
   album fields. Always showing the full track list beside the album fields makes final tag
   checks faster.
7. **B-205 ("Changed by this run" wording):** `frontend/src/lib/gateChanges.ts` labels
   album-field changes as `"album and all 15 tracks"`, which reads as if tags are written
   to an album rather than copied onto every track's file tags.

All engine and UI behavior stays general: no workflow-specific field names (such as
`rf_vinyl_log`) are hardcoded (AGENTS.md non-negotiable 1).

## Behavior
### Opt-in grouping on `tags.choose` (B-198; amends CHOICE-GROUPS-1, -2)
- REVIEW-POLISH-1: `TagsChooseParams.group_by` MUST default to `None` (unset) instead of
  `albumartist`. When unset, the choice review stores `group_by: null` and the `/review`
  tab MUST NOT show the "Group by …" switch. Setting `group_default: true` when `group_by`
  is unset MUST fail workflow validation.
- REVIEW-POLISH-2: In `examples/workflows/main.yaml`, `genre-bucket` MUST set
  `group_by: albumartist` and `group_default: true`; `holiday-check`, `artist-variants`,
  and `artist-names` MUST set `group_by: albumartist` with `group_default` off. Other
  `tags.choose` steps (`album-kind`, `vinyl`, `dates-missing`) MUST leave `group_by` unset.

### Multiple search-link lists per `tags.choose` step (B-199; amends SEARCH-LINKS-4 to -7)
- REVIEW-POLISH-3: `TagsChooseParams.search_links` MUST accept either a single list name
  (`str`) or a non-empty list of list names (`list[str]`), each matching `LINK_LIST_PATTERN`
  (duplicates ignored, order kept). When any named list is missing from the profile, the
  step MUST log a warning naming the missing list and continue with the remaining lists
  (never failing an unattended run, SEARCH-LINKS-5).
- REVIEW-POLISH-4: Choice review API payloads MUST resolve all listed link lists in order
  and return them grouped by list name (`search_link_groups`) so the card renders each list
  on its own compact labelled row (e.g. `Artist: [Search Discogs] ...`, `Release: [Search
  Discogs] ...`), keeping duplicate site names across lists distinct. Single-string configs
  remain valid and backward-compatible. A choice group card (SEARCH-LINKS-7) MUST show
  links when every ticked review shares the same resolved list names and artist, showing
  only lists whose entries do not use album-specific placeholders (`{album}`, `{query}`)
  (so `artist` appears on group cards while `release` stays on each album's own card).
- REVIEW-POLISH-5: In `examples/workflows/main.yaml`, `genre-bucket` and `vinyl` MUST set
  `search_links: [artist, release]`.

### Highlighting matched `show` facts on choice cards (B-200; amends TAGS-CHOOSE-4)
- REVIEW-POLISH-6: When a choice review is created, the step MUST compute
  `matched_shown: list[str]` — the subset of `show` field names referenced by positive
  (non-negated) terms in the winning suggested option's `suggest.when` query whose
  individual term matches the album. Negated terms (such as `^album::[(]Vinyl[)]$`) MUST
  NOT be added to `matched_shown`. Terms count only from OR alternatives whose every term
  matched. If no option is suggested, or the suggestion came from choice memory
  (CHOICE-MEMORY-5) or a rules file rather than `suggest.when`, `matched_shown` MUST be
  empty. On choice group cards, per-album `matched_shown` remains available where `show`
  fields are displayed. No field names are hardcoded.
- REVIEW-POLISH-7: On the choice card's `show` table (`choice-shown`), each row whose field
  is in `matched_shown` MUST be visually marked with a colour highlight and a small
  "matched" badge. The table MUST render subtle row borders (`withRowBorders`) and keep the
  field-name and value columns close together (compact width, not stretched across the full
  card width).

### Final-write review card polish (B-202, B-203, B-204, B-205; amends REVIEW-4, REVIEW-13, COVER-PICKER-22)
- REVIEW-POLISH-8: Cover image endpoints (`GET /api/albums/{id}/art` and
  `GET /api/profiles/{profile}/art/{sha256}`) MUST accept an optional `size` query
  parameter (bounded integer, e.g. `64..1200`, defaulting to 128 when `thumb=1` is set
  without `size`) that resizes the longest side to at most `size` pixels without upscaling
  smaller originals. `AlbumCheck`'s 300×300 px cover preview MUST request at least `size=600`
  (sharp on 2× HiDPI displays), while library-grid and small diff thumbnails keep 128 px.
- REVIEW-POLISH-9: An `edit: true` review gate (`final-write`, REVIEW-13) MUST create one
  gate per album (matching `tags.choose` and `library.move`) so every album on `final-write`
  gets its own consistent card regardless of whether it came from a single-album or
  multi-album run. A gate MAY be decided while its run is queued or running (another
  album's gate already let it go on): as in TAGS-CHOOSE-3a the decision is queued as a
  worker job (`gate_apply` for continue, `review_reject` for reject, which undoes nothing
  for `on_reject: stop`), and only a run that is gone or has finished refuses it
  (2026-12-17 Cooldown audit).
- REVIEW-POLISH-10: `review` `with.show` MUST accept either a flat list of album field
  names (existing behavior) or a `{album: [...], item: [...]}` mapping (like
  `library.move` LIBRARY-MOVE-18), storing `shown_items` (or passing `show.item`) on the
  gate so no field names are hardcoded in engine or UI code. On an `edit: true` review
  gate (`final-write`, REVIEW-13), when item fields are configured (or any item field
  changed), the card MUST always display the album's full track list without collapsing it
  behind "All fields", placed to the right of the album fields on wide viewports (wrapping
  below on narrow screens). Track cells remain editable like album cells (REVIEW-14). In
  `examples/workflows/main.yaml`, `final-write` MUST configure `show: {album: [...],
  item: [...]}` with its track columns.
- REVIEW-POLISH-11: In a gate's "Changed by this run" table (REVIEW-4, `gateChanges.ts`),
  changes affecting both the album row and tracks MUST NOT read `"album and all N tracks"`.
  When all `N` tracks and the album row changed, the wording MUST read
  `"all N tracks (album field)"` (for 1 track: `"<track label> (album field)"`; for a
  subset: `"<tracks> (album field)"`; for album-only with no track rows: `"album field"`).

## Interfaces
```python
# backend/src/rifferr/steps/tags_choose.py
class TagsChooseParams(BaseModel):
    group_by: FieldName | None = None                    # was "albumartist" (REVIEW-POLISH-1)
    search_links: str | list[str] | None = None          # was str | None (REVIEW-POLISH-3)

# backend/src/rifferr/core/choices.py & api/models.py
class SearchLinkGroup(BaseModel, frozen=True):
    name: str
    links: list[SearchLink]

class ChoiceReview(BaseModel, frozen=True):
    link_lists: list[str] = Field(default_factory=list)  # replaces/extends single link_list
    matched_shown: list[str] = Field(default_factory=list)  # REVIEW-POLISH-6
    search_link_groups: list[SearchLinkGroup] = Field(default_factory=list)  # REVIEW-POLISH-4
    # existing search_links: list[SearchLink] kept for compatibility or flattened
# backend/src/rifferr/steps/review.py
class ReviewShow(BaseModel, frozen=True):
    album: list[FieldName] = Field(default_factory=list)
    item: list[FieldName] = Field(default_factory=list)

class ReviewParams(BaseModel):
    show: list[FieldName] | ReviewShow = Field(default_factory=list)  # REVIEW-POLISH-10
```

```http
GET /api/albums/{album_id}/art?profile={p}&thumb=1&size=600
GET /api/profiles/{profile}/art/{sha256}?thumb=1&size=600
```

## Examples
```yaml
# examples/workflows/main.yaml
- id: genre-bucket
  uses: tags.choose
  with:
    show: [subgenres, genres]
    options_from: genres.yaml
    rank_by: subgenres
    custom: [genres]
    learn: true
    group_by: albumartist
    group_default: true
    search_links: [artist, release]

- id: vinyl
  uses: tags.choose
  with:
    search_links: [artist, release]
    show: [rf_vinyl_txt, rf_vinyl_log, rf_vinyl_nfo, rf_vinyl_folder, media, album]
    # group_by omitted -> no "Group by albumartist" switch
    options:
      - label: Vinyl
        suggest: { when: "rf_vinyl_txt:1.. , rf_vinyl_log:1.. , rf_vinyl_nfo:1.." }
```
For an album with `rf_vinyl_log = 1` and `rf_vinyl_txt = 0`, `matched_shown` is
`["rf_vinyl_log"]`. On the card, the `rf_vinyl_log` row is highlighted with a `matched`
badge, columns sit tightly together with row lines, and both `artist` and `release` search
buttons are shown.

On `final-write`:
- Cover preview loads at `size=600` (sharp at 300×300 CSS px on 2× screens).
- Full track list renders uncollapsed to the right of the album fields.
- A genre change to all 15 tracks reads `all 15 tracks (album field)` instead of
  `album and all 15 tracks`.

## Extensibility
- `matched_shown` works for any `tags.choose` step and any `show` / `suggest.when` fields,
  including plugin-defined album facts and custom step types using `ctx.request_choice`.
- `search_links` accepts any combination of built-in or user-defined lists from
  `profile.yaml` `choices.search_links`.
- `size` on cover art endpoints is bounded (`64..1200`) and cached/computed server-side;
  callers cannot request arbitrary huge dimensions.

## Security & safety
- `size` query parameter is strictly validated as an integer within `64..1200` (`422`
  otherwise); existing `Content-Security-Policy: default-src 'none'` and bounded-read
  guards (COVERS-SEARCH-20, -23) stay unchanged.
- Search links remain plain anchors with `rel="noopener noreferrer"`; Rifferr never
  fetches them (SEARCH-LINKS-1, -4).
- `matched_shown` field names and values render as plain text (REVIEW-QUEUE-17).

## Non-goals
- Hardcoding vinyl or genre field names in backend or frontend code.
- Adding new cover search providers or changing cover candidate dimensions (covered by
  F-COVER-SIZES).
- Changing `group_by` behavior once enabled (CHOICE-GROUPS-3 to -15 stay as implemented).

## Open questions
Resolved (author, 2026-12-17):
1. ~~Multi-list search button labels (REVIEW-POLISH-4)?~~ One compact labelled row per list
   (`Artist: [...]`, `Release: [...]`), and on artist group cards show only lists without
   album-specific `{album}`/`{query}` placeholders.
2. ~~Which options feed `matched_shown` (REVIEW-POLISH-6)?~~ Only the winning suggested
   option's `suggest.when`; per-album `matched_shown` stays visible on choice group cards
   where `show` fields are shown.
3. ~~Final-write grouping (B-203 / REVIEW-POLISH-9)?~~ Option A: `edit: true` review gates
   create one gate card per album so every album on `final-write` is consistent across
   single-album and multi-album runs.
4. ~~Track columns on `final-write` (B-204 / REVIEW-POLISH-10)?~~ Extend `review`
   `with.show` to accept `{album: [...], item: [...]}` (keeping a flat list as album-only),
   and configure `final-write`'s track columns in `examples/workflows/main.yaml`.

## Tasks
- [x] PR 1 (B-198, B-199): opt-in `group_by`, list-valued `search_links`, `main.yaml`, schema/TS regen (REVIEW-POLISH-1 to -5)
- [x] PR 2 (B-200): `matched_shown` backend extraction, choice-card highlight badge, compact columns & row borders (REVIEW-POLISH-6, -7)
- [x] PR 3 (B-202..B-205): HiDPI cover preview `size`, final-write grouping consistency, uncollapsed side-by-side track list, `gateChanges` wording (REVIEW-POLISH-8 to -11)
- [x] Move B-198, B-199, B-200, B-202..B-205 to Done in `BACKLOG.md`; update `docs/CHANGELOG.md` and `docs/testing-checklist.md`
