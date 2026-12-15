# F-CHOICE-SCOPE: Show what a choice changes, and offer "no change" as an option
Status: Approved
Milestone: M5

## Context
Builds on S-TAGS-CHOOSE, F-CHOICE-GROUPS (matching tracks, group cards), F-CHOICE-MEMORY
(`offer_unchanged`) and C-ALBUM-FACTS (`rf_share_<name>`, ALBUM-FACTS-10). Architecture §2a, §4.

The author's testing (2026-12-15) found a problem with `holiday-check` in
`examples/workflows/main.yaml`. It suggests Christmas with
`suggest: { when: "rf_christmas_hits:1.." }`. A suggested option is preselected
(TAGS-CHOOSE-2), so one track titled "Sleigh Ride" preselects `genres: [Christmas]` for the
**whole album**. The card doesn't make clear that the change covers every track, or how few
tracks matched.

The fix has a workflow part and a general part:

- Workflow (`main.yaml`): suggest a holiday only when at least half the tracks match
  (`rf_share_christmas_hits:50..`). Otherwise preselect "Not a holiday album", which
  changes nothing. Albums with any hit still stop at `holiday-check`, because a holiday EP
  can have a plain album name.
- General (engine and UI): `tags.choose` today drops options that change nothing
  (TAGS-CHOOSE-1), so a preselectable "keep as is" option isn't possible. This spec adds
  one. It also makes every card that uses `show_tracks` say how many tracks matched, which
  words matched, and that an album field change covers every track.

The 50 % threshold and keyword lists live in workflow YAML and the profile's beets config,
never in engine code (CLAUDE.md non-negotiable 1).

## Behavior
### "No change" options
- CHOICE-SCOPE-1: A listed option (`options:`) MAY have `actions: []`. Such a **no-change
  option** MUST always be offered, whatever the album's values, and its preview MUST say
  "Changes nothing". It MAY have `suggest`, which follows TAGS-CHOOSE-2 like any option.
  Amends TAGS-CHOOSE-1 and TAGS-CHOOSE-13 (which allowed empty actions only for the
  `known_name_option`). A rules-file rule (`options_from`) with empty actions stays a
  validation error.
- CHOICE-SCOPE-2: Choosing a no-change option MUST be an ordinary `choose` decision: no
  ChangeSet, the lane continues, and the step output `choices` records its label as
  `chosen` (TAGS-CHOOSE-11). With `remember:`, it MUST NOT be remembered
  (CHOICE-MEMORY-4 skips it): it sets nothing, and an album that needs no change is usually a
  one-off, not a habit of its artist (author, 2026-12-15).
- CHOICE-SCOPE-3: A no-change option MUST NOT count as a changing option for `when_single:
  auto` (TAGS-CHOOSE-7) or as a reason for a review under `when_none: skip`
  (TAGS-CHOOSE-14), as CHOICE-MEMORY-2 says for "current" options.
- CHOICE-SCOPE-4: On a group card (CHOICE-GROUPS-5), a no-change option is offered by every
  ticked album, so it sorts with the most-offered options. The group's preselection stays
  the option suggested for the most ticked albums; on a tie, the earlier option in the card's
  order wins (CHOICE-GROUPS-5 unchanged). Deciding a group with it marks each album
  `unchanged` (CHOICE-GROUPS-6). Example: a group of 3 albums where 1 is suggested Christmas
  and 2 are suggested "Not a holiday album" preselects "Not a holiday album", and the row of
  the first album says "suggests Christmas" (CHOICE-GROUPS-14).

### Card clarity for `show_tracks`
These apply to every `tags.choose` step that sets `show_tracks` (CHOICE-GROUPS-12), not only
`holiday-check`.
- CHOICE-SCOPE-5: Each choice review MUST store the album's track count (`tracks`). The
  "Matching tracks" list MUST have a count header: "1 of 12 tracks match". When every track
  matches, the card keeps "all 12 tracks" (CHOICE-GROUPS-12 unchanged).
- CHOICE-SCOPE-6: Each listed track's title MUST highlight the parts the fact's query
  matched. When the review is created, the step asks the backend for match spans
  (C-BACKEND amendment below) for the `title` field of each matched track and stores them
  (`MatchedTrack.spans`, character offsets into `title`). The card marks those spans
  (`<mark>`). A track with no spans shows its title unmarked.
- CHOICE-SCOPE-7: An option whose actions change at least one **album** field MUST say
  "applies to the whole album (12 tracks)" in its preview, using the stored track count.
  An option that changes only item fields doesn't. A no-change option doesn't.

### C-BACKEND amendment this spec needs
- BACKEND-new (number assigned on approval): A backend MAY implement
  `match_spans(query: str, item: ItemSnapshot, field: str) -> list[tuple[int, int]]`: the
  `[start, end)` character ranges of `field`'s value that the query's terms on that field
  matched. Only regular-expression terms (`field::re`) and substring terms (`field:text`,
  matched ignoring case as beets does) produce spans; any other term (numeric, exact,
  fuzzy, terms on other fields) produces none. Overlapping ranges are merged. Terms combined
  with OR all count; a negated term (`^field:x`) produces none. The default returns `[]`.
  `BeetsBackend` parses the query with beets' own parser and walks its query objects; it
  MUST NOT evaluate templates or touch files. `FakeBackend` implements the same rules for
  its query subset.

### Reference workflow
- CHOICE-SCOPE-8: `examples/workflows/main.yaml` `holiday-check` MUST:
  - keep its query (any hit stops the album);
  - suggest Christmas with `when: "rf_share_christmas_hits:50.."` and Halloween with
    `when: "rf_share_halloween_hits:50.."`;
  - add a last option `{label: "Not a holiday album", actions: [], suggest: {when:
    "rf_christmas_hits:1.. , rf_halloween_hits:1.."}}`, so it is preselected when neither
    holiday reaches 50 %. (The first suggested option in file order wins, TAGS-CHOOSE-2.)

  An album-name match counts every track (items carry the album name,
  `examples/beets/holiday-facts.yaml`), so its share is 100 % and Christmas is preselected.

## Interfaces
```yaml
options:
  - label: Christmas
    suggest: { when: "rf_share_christmas_hits:50.." }
    actions: [{ set: { genres: [Christmas] } }]
  - label: Halloween
    suggest: { when: "rf_share_halloween_hits:50.." }
    actions: [{ set: { genres: [Halloween] } }]
  - label: Not a holiday album
    suggest: { when: "rf_christmas_hits:1.. , rf_halloween_hits:1.." }
    actions: []
```

```
ChoiceOffer: + no_change: bool                  # actions: [] (-1)
ChoiceOffer: + album_scope: bool                # changes an album field (-7)
ChoiceReview: + tracks: int                     # the album's track count (-5)
MatchedTrack: + spans: list[[int, int]]         # offsets into title (-6)
LibraryBackend.match_spans(query, item, field) -> list[tuple[int, int]]   # optional
```
UI: the choice card and group card in `pages/ReviewPage.tsx` (header, `<mark>`, preview line).

## Examples
"Punk Junkies" (12 tracks), one titled "Christmas in Prison":
- `rf_christmas_hits` = 1, `rf_share_christmas_hits` = 8. The album stops at
  `holiday-check`. Christmas is offered but not preselected; "Not a holiday album" is.
- The card says "Matching tracks: 1 of 12 tracks match", lists "7. **Christmas** in Prison"
  with "Christmas" marked, and the Christmas option says "Set genres to Christmas. Applies to
  the whole album (12 tracks)".
- The reviewer presses Choose. No ChangeSet; the album goes on to `vinyl`.

"A Very Special Christmas" (15 tracks): the album name matches, so every track matches. The
card says "all 15 tracks (christmas_hits)", and Christmas is preselected.

## Extensibility
- Any workflow can use a no-change option on any `tags.choose` step, with any `suggest`.
- Plugin backends get highlighting by implementing `match_spans`; without it, titles show
  unmarked.
- Fixed: the 20-track limit and "and N more" of CHOICE-GROUPS-12.

## Security & safety
- `match_spans` only reads snapshot values; no file access, no template evaluation.
- Spans are offsets, not HTML. The UI builds `<mark>` elements from them and never inserts
  title text as HTML.

## Non-goals
- Per-track genres (only the matching tracks get Christmas). Albums keep one genre.
- Changing the keyword lists in `examples/beets/holiday-facts.yaml`.
- Highlighting terms on fields other than `title`, or for non-regex, non-substring terms.
- Making `group_by` opt-in (B-198 is a separate fix).

## Open questions
1. Resolved (author, 2026-12-15): the "no change" shape is an option with
   `actions: []` (-1), not a step-level "suggest Skip when <query>". Why: it reuses
   `suggest`, shows as a normal option with a label the workflow chooses, and works on group
   cards without new rules.
2. Resolved (author, 2026-12-15): highlighting covers regex and substring terms on
   `title` only; other query types highlight nothing (-6, BACKEND amendment).
3. Resolved (author, 2026-12-15): no-change choices are not remembered (-2).
4. Resolved (author, 2026-12-15): with `when_single: auto`, an album offered one changing
   option plus a no-change option goes to review; it is not auto-applied (-3). Offering
   "no change" means a person decides, the same as a "current" option.

## Tasks
- [x] Tag-choose: allow and always offer `actions: []` options; outputs; `when_single` and
  `when_none` counting; group decisions (-1 to -4).
- [ ] Store `tracks` on choice reviews; count header (-5).
- [ ] `match_spans` on the protocol, `BeetsBackend` and `FakeBackend`, with beets contract
  tests for regex and substring terms; store spans; `<mark>` in the card (-6).
- [x] "Applies to the whole album (N tracks)" in option previews (-7).
- [x] `main.yaml` `holiday-check` options; `rifferr validate ../examples/workflows/*.yaml`
  (-8).
- [ ] Regenerate schemas and the TS client.
- [ ] Playwright: a 12-track album with one matching title preselects "Not a holiday
  album", shows "1 of 12 tracks match" with the keyword marked, and choosing it leaves the
  album unchanged.
