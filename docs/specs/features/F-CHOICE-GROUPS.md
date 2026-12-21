# F-CHOICE-GROUPS: Decide choice reviews by album artist, and show matching tracks
Status: Implemented
Milestone: M5

## Context
Architecture §2a (review queue) and §4 (tag scripts). The reference workflow's `genre-bucket`
step (S-TAGS-CHOOSE) opens one choice review per album. On a large batch that is one click
per album, even when ten albums by the same artist all belong in the same bucket. The author
asked for a toggle on that stage that shows a whole album artist at a time, so the artist's
albums can be put into one bucket together (2026-11-28).

Deciding by artist will put an artist's seasonal album into the artist's usual bucket, for
example a punk band's Christmas record into Punk. So the author also asked for a step after
the genre choice. It flags any album whose album name or a track title contains a holiday
keyword and sends it to manual review (2026-11-28). Most of that step already exists as data:
- named item counts (C-ALBUM-FACTS ALBUM-FACTS-2) count the album's tracks that match a beets
  query;
- a `tags.choose` step's `query` can test those counts.

The step is missing one thing: the reviewer can't see *which* track matched. This spec adds
that to S-TAGS-CHOOSE (TAGS-CHOOSE-14). The keywords are profile data, never engine code.

This spec extends F-REVIEW-QUEUE (REVIEW-QUEUE-11, -21), F-UI-REFRESH (UI-REFRESH-13, the
per-step tabs), F-DASHBOARD (DASHBOARD-13, bulk decisions) and S-TAGS-CHOOSE.

## Behavior
Grouped choice reviews
- CHOICE-GROUPS-1: A `tags.choose` step MAY set `group_by: <field>`, an album field. The
  default is `albumartist`. Each choice review MUST store the album's `group_by` value when
  it is created, so a group refers to what the reviewer saw.
- CHOICE-GROUPS-2: A `/review` tab for a `tags.choose` step with at least two pending
  reviews MUST offer a switch "Group by <field>", where <field> is the step's `group_by`
  field. The page keeps it in the URL (`?group=1`) and remembers it per step in the
  browser. With the switch off, the tab MUST be unchanged.
- CHOICE-GROUPS-3: With the switch on, the tab MUST show one group card per distinct
  `group_by` value among that step's pending reviews, in order of each group's oldest
  review. A group with one album MUST show the ordinary choice card. Matching values MUST
  compare exactly as stored: "Bad Religion" and "bad religion" are two groups. An empty
  value MUST form a group of its own, labeled "(no <field>)".
- CHOICE-GROUPS-4: A group card MUST list each album with its name and original year (else year, else no year), formatted as
  `Album (1979)` per TAGS-CHOOSE-4, and the step's
  `show` fields, each with a checkbox that starts ticked and a link that opens the album's own
  card. An album left unticked MUST stay pending, to be decided on its own.
- CHOICE-GROUPS-5: The group card's options MUST be the union, by label, of the ticked
  albums' offered options (TAGS-CHOOSE-1, -8, -9), plus `custom`. They MUST be ordered by
  how many ticked albums offer each option, most first, then by best rank on any album, then
  file order. Each option MUST say how many ticked albums it changes ("changes 7 of 9"). The
  suggestion MUST be the option suggested for the most ticked albums. On a tie the earlier
  option in that order wins, and when no album has a suggestion nothing is preselected.
  Custom entry MUST behave as on a single card (TAGS-CHOOSE-4), except that every group
  custom field starts empty (B-231). Amended 2026-12-21 by F-FIELD-SUGGEST.
  Text and list fields use the group's profile and album scope for suggestions.
  A suggestion changes neither the ticked albums nor their decisions.
- CHOICE-GROUPS-6: Deciding a group MUST be `POST /api/choices/decisions {ids, decision,
  option?, values?, note?}`, with at most 500 ids. Each ticked review MUST be decided as if
  decided alone (TAGS-CHOOSE-5, -6):
  - one ChangeSet per album, journaled before anything changes;
  - rationale "<label> (chosen in review, grouped by <field>)[: note]";
  - for an album where the chosen option changes nothing, or which doesn't offer it, the
    actions are still run on its current values (TAGS-CHOOSE-5). If they change nothing, the
    review is decided with no ChangeSet.
  The response MUST list each id with its result (`decided`, `unchanged`, `failed` with the
  reason, `already_resolved`). The page MUST report the failed ones and leave them pending
  (DASHBOARD-13).
- CHOICE-GROUPS-7: `skip` and `reject` on a group MUST apply to each ticked album as on a
  single card (TAGS-CHOOSE-6, `on_reject`).
- CHOICE-GROUPS-8: With `learn: true`, a grouped custom decision MUST update the rules file
  once (TAGS-CHOOSE-10), from the union of the ticked albums' unmatched `rank_by` values.
  With `learn: true`, grouped fallback decisions also learn the chosen bucket using each
  ticked album's own unmatched values, through the existing grouped Custom learning and
  undo path (B-234). Unticked albums contribute no values.
- CHOICE-GROUPS-9: Only reviews that are pending when the page loads, or that arrive while it
  is open, are grouped. A review that arrives later MUST join its group card live (SSE
  `choice.requested`), unticked, marked "new". A group decision MUST NOT include it until
  someone ticks it. Lanes are unchanged: each album's lane resumes when its own review is
  decided (C-LANES).
- CHOICE-GROUPS-10: AI suggestions (F-AI-SUGGEST) stay per album. A group card MUST show each
  album's AI suggestions next to its row, never preselected, and MUST NOT send any AI
  request of its own.
- CHOICE-GROUPS-11: A Playwright test MUST cover grouping three albums of one album artist,
  unticking one, choosing a bucket, finding two ChangeSets and one card left, and undoing the
  run.

Matching tracks on a choice card (amends S-TAGS-CHOOSE as TAGS-CHOOSE-14)
- CHOICE-GROUPS-12 (TAGS-CHOOSE-14): A `tags.choose` step MAY set `show_tracks`: either
  `{query: <beets item query>}` or `{facts: [<name>, ...]}`, naming album facts of
  ALBUM-FACTS-2. The latter reuses those facts' queries, so keywords are written only once.
  When the review is created, the step MUST store the album's tracks that match, each by its
  track label ("3. Title", REVIEW-4) with its title. The card MUST list them under "Matching
  tracks" with the name of the fact each matched, at most 20 and then "and N more". When
  every track matches, the card MUST say "all N tracks" with the fact names, not list them.
- CHOICE-GROUPS-13: A `show_tracks` fact name not configured in the profile's beets config
  MUST be a validation error naming the fact (`rifferr validate --profile`). A query that
  doesn't parse MUST fail the step for that album (RUN-5 `on_error`).
- CHOICE-GROUPS-14 (added 2026-12-04, approved by the author): A group card MUST flag each
  album whose own suggestion (`ChoiceReview.suggested`) differs from the group's preselected
  option: its row shows "suggests <label>" in the warning tone (or "no suggestion" when it
  has none while the group has one), and the header says "N albums suggest something else".
  The preselection rule (CHOICE-GROUPS-5) is unchanged. Why: the author applied the
  majority's Collaboration to a group without seeing that an album suggested otherwise
  (2026-12-04).

Keeping albums out of groups (added 2026-12-04, approved by the author)
- CHOICE-GROUPS-15: A `tags.choose` step MAY set `group_when: <beets album query>`, and a
  profile MAY set `choices.group_when` as the default for every `tags.choose` step. The
  step's value wins; a step's `group_when: ""` turns the profile default off. The query MUST
  be evaluated when the review is created, with album facts (ALBUM-FACTS-3), and the result
  stored on the review (`grouped`). An album that doesn't match MUST always show as its own
  ordinary card: never in a group card, and never in the "(no <field>)" group. With no
  `group_when` anywhere, grouping is unchanged. Why: album kinds (Collaboration, Split,
  Soundtrack, Compilation) share one label as album artist, so grouping by `albumartist`
  put unrelated albums on one card (2026-12-04).
- CHOICE-GROUPS-16: A `group_when` query that doesn't parse MUST fail the step for that
  album (RUN-5 `on_error`), as `remember.when` does.

## Interfaces
```python
class ShowTracks(BaseModel, frozen=True):
    query: str | None = None             # beets item query
    facts: list[str] = []                # ALBUM-FACTS-2 names, without the rf_ prefix
    # exactly one of the two

class TagsChooseParams(BaseModel):       # additions
    group_by: str = "albumartist"
    group_when: str | None = None        # CHOICE-GROUPS-15; "" turns the profile default off
    show_tracks: ShowTracks | None = None

class MatchedTrack(BaseModel, frozen=True):
    label: str; title: str; facts: list[str]

class ChoiceReview(BaseModel, frozen=True):  # additions
    group_value: str | None
    grouped: bool = True                 # CHOICE-GROUPS-15; False: always its own card
    matched_tracks: list[MatchedTrack]
    matched_all: bool

class BulkChoiceDecision(BaseModel):
    ids: list[str]                       # 1..500
    decision: Literal["choose", "skip", "reject"]
    option: str | None = None            # label, or "custom"
    values: dict[str, FieldValue] | None = None
    note: str | None = None

class BulkChoiceResult(BaseModel, frozen=True):
    id: str
    result: Literal["decided", "unchanged", "failed", "already_resolved"]
    changeset_id: str | None = None
    reason: str | None = None
```
- Backend protocol: the step needs the matching items of an album for an item query, which
  `backend.matches` on item snapshots already gives, and the item query behind a named fact
  (`LibraryBackend.album_fact_queries() -> Mapping[str, str]`, new, read-only). FakeBackend
  implements both (ALBUM-FACTS-6).
- Route: `POST /api/choices/decisions`, a mutating endpoint under F-SECURITY. One worker job
  `choice_apply` per album, as for a single decision.
- UI states of a group card: loading, ready, deciding (progress "4 of 9"), partly failed
  (failed rows marked with the reason, still ticked), done (the card disappears).

As implemented (2026-11-28; `rifferr.steps.tags_choose`, `api/routes/review.py`,
`components/ChoiceGroupView.tsx`):
- `ChoiceReview` also stores `group_by`, `album`, `year`, `matched_more` and
  `matched_facts`; `MatchedTrack` has `item_id`. They live in the review's JSON body, so the
  `choice_reviews` table is unchanged.
- The route's results are `queued` (a `choice_apply` job carries the choice out; an album
  the choice doesn't change ends with no ChangeSet), `decided` (skip/reject),
  `already_resolved` and `failed`. `unchanged` isn't known until the job has run, so it
  isn't a route result.
- Every ticked review is checked before any is decided, and runs are settled once at the
  end. Deciding one album can requeue the run (LANES-8), and the per-review "run is
  waiting" check would then refuse the rest although their lanes still wait.
- An album that doesn't offer the chosen label gets that option's actions from a review
  that does (`borrowed` in the job payload).
- `learn` (CHOICE-GROUPS-8): the first ticked review that learns gets the union of the
  unmatched values; the others are told not to learn.
- Fact names are checked by `rifferr validate --profile` from the beets config files, read
  without importing beets (`beets_config.inspect_config(...).album_facts`). At run time an
  unknown name fails the step.
- The group switch keeps its own state and also writes `?group=` and browser storage. In
  the workflow hub the URL is rewritten, so storage is what carries it over a reload.
- When a group decision leaves albums undecided, the step section shows which ones and why,
  since the group may shrink to single cards once the others leave.

## Examples
Reference workflow (`examples/workflows/foobar-style.yaml`):
```yaml
  - id: genre-bucket
    uses: tags.choose
    with:
      show: [subgenres, genres]
      options_from: genres.yaml
      rank_by: subgenres
      custom: [genres]
      learn: true
      group_by: albumartist          # the default, written out for the toggle
  # Holiday albums: deciding by artist puts a seasonal album into the artist's usual bucket.
  # An album whose name or any track title has a holiday keyword waits here. Picking the
  # holiday replaces the bucket (author, 2026-11-28); Skip keeps it.
  - id: holiday-check
    uses: tags.choose
    with:
      query: "rf_christmas_hits:1.. ^genres:Christmas , rf_halloween_hits:1.. ^genres:Halloween"
      show: [genres, subgenres]
      show_tracks: { facts: [christmas_hits, halloween_hits] }
      options:
        - label: Christmas
          suggest: { when: "rf_christmas_hits:1.." }
          actions: [{ set: { genres: [Christmas] } }]
        - label: Halloween
          suggest: { when: "rf_halloween_hits:1.." }
          actions: [{ set: { genres: [Halloween] } }]
      custom: [genres]
```
beets config (`examples/beets/holiday-facts.yaml`, to copy into the profile's beets config).
Each fact is an item query over the track title and the album name. Words left out because
they flag too many ordinary titles are kept as comments in the example file.
```yaml
rifferr:
  album_facts:
    christmas_hits: >-
      'title::(?i)\b(christmas|xmas|x-mas|noel|noël|navidad|weihnacht(en)?|kerstmis|yule(tide)?|santa claus|santa baby|saint nick|st\.? nick|sleigh|jingle bells?|mistletoe|reindeer|rudolph|frosty the snowman|nutcracker|silent night|o holy night|deck the halls?|wassail|carols|caroll?ing|nativity|little drummer boy|happy holidays|holiday season|season.?s greetings|winter wonderland|let it snow|twelve days|krampus|grinch|scrooge|chestnuts|tinsel|north pole|hanukk?ah|chanukk?ah)\b'
      , 'album::(?i)\b(… same list …)\b'
    halloween_hits: >-
      'title::(?i)\b(hallowe.?en|samhain|all hallows|trick[- ]or[- ]treat(ing)?|jack[- ]o.?[- ]lanterns?|monster mash|d[ií]a de (los )?muertos|october 31(st)?|spook(y|iest))\b'
      , 'album::(?i)\b(… same list …)\b'
```
Left out on purpose:
- Christmas, too noisy: holiday, snow, winter, december, carol, bells, angel(s), star,
  gift(s), merry, elf/elves, jul, advent, stocking(s), santa alone (Santa Monica).
- Halloween, horror words (author, 2026-11-28): ghost(s), ghoul(s), zombie(s), witch(es),
  vampire(s), werewolf, haunted, haunting, graveyard, cemetery, pumpkin(s), goblin(s),
  skeleton(s), creature, thriller, night of the living dead.

The exact query quoting is pinned while implementing (Open question 2).

- Nine pending genre cards, seven by "Bad Religion". Switch on: one group card with seven
  rows and two single cards. "Punk" changes 7 of 7 and is suggested. Untick *Christmas
  Songs*, choose Punk: six ChangeSets, the *Christmas Songs* card is left.
- Had *Christmas Songs* been grouped as Punk, `holiday-check` would then ask about it.
  Matching tracks would show "all 6 tracks (christmas_hits)", because the album name
  matches. Christmas is suggested.
- An album with track "7. Silent Night" only: matching tracks "7. Silent Night
  (christmas_hits)".

## Extensibility
`group_by` is any album field. The holiday step is plain workflow data: other users add
their own facts (Hanukkah, Diwali, Eid albums, children's music) without code. Plugin steps
using `ctx.request_choice(...)` get grouping and `show_tracks` for free, since both live in the
choice review.

## Security & safety
The bulk route follows F-SECURITY: JSON only, Origin and Host checks. It caps ids at 500.
Each album goes through the normal ChangeSet path, journaled first. No route writes tags
directly. Track titles render as text (REVIEW-QUEUE-17).

## Non-goals
- A grouped "Ask AI" (one request for the whole artist).
- Remembering an artist's bucket for future runs (backlog).
- Grouping steps other than `tags.choose`; ChangeSets and gates already have bulk selection.
- Highlighting the matched words inside a title. Beets queries don't report match spans.

## Open questions
1. Should the group switch default to on for big batches (e.g. 20 or more pending cards in
   the tab)? This draft defaults to off.
2. ~~Fact queries with OR and NOT?~~ Resolved 2026-11-28 while implementing: beets parses
   ` , ` as OR between groups of AND terms, `^` negates one term, and quoted regexes with
   spaces survive the beets config. One step covers both holidays. Pinned by
   `tests/backends/beets/test_choice_groups.py`, which reads the example files themselves.

## Tasks
- [x] Model: `group_by`, `show_tracks`; validation of fact names (CHOICE-GROUPS-1, -12, -13)
- [x] `LibraryBackend.album_fact_queries`; FakeBackend and beets; contract test for OR/NOT queries
- [x] Step stores `group_value` and matched tracks; choice store columns
- [x] `POST /api/choices/decisions`; per-album jobs; results; `learn` once (CHOICE-GROUPS-6, -8)
- [x] Group switch, group card, live join, matching tracks list; Vitest
- [x] Playwright spec (CHOICE-GROUPS-11)
- [x] Example workflow steps, `examples/beets/holiday-facts.yaml`, `docs/coverage.md` line 14
- [x] Regenerate schemas and the TS client
- [x] `group_when` on the step and `choices.group_when` in the profile; `grouped` on reviews (CHOICE-GROUPS-15, -16)
- [x] Ungrouped reviews as their own cards; Settings field; Vitest
- [x] main profile sets `choices.group_when`; main.yaml drops the repeated `remember.when`

- [x] B-234: grouped fallback learning uses each decided album's unmatched values; undo
  removes learned rules, and unticked albums are excluded.
- [x] B-231/B-235: group Custom still starts empty for all fields, and individual album
  rows display the original/reissue/missing year as specified in TAGS-CHOOSE-4.
