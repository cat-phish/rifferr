# S-TAGS-CHOOSE: `tags.choose` step (a review with choices)
Status: Implemented
Milestone: M5

## Context
Architecture §2a and §3. A `review` gate can only continue or reject, and a `tags.script`
ChangeSet can only be accepted (in part) or rejected. Some decisions need a person to pick
one of several outcomes, with the likely one preselected, or type a value. The reference
workflow needs this for (author, 2026-11-23):
- album kind: split, collaboration, soundtrack or compilation, for every album with several
  album artists and every soundtrack or compilation;
- the broad genre bucket, for every album, with a custom entry;
- dates still missing after the copy rules (custom entry only).

Each option is a list of tag-script actions, so the result is an ordinary ChangeSet
(non-negotiable 3) that goes through the engine, the journal and undo. Only the album's lane
waits (non-negotiable 6).

## Behavior
- TAGS-CHOOSE-1: For each album the step's query matches, the step MUST evaluate every option's
  actions against the album (`rifferr.tagscript.run_script`) and keep the options that change
  something, plus `custom`.
- TAGS-CHOOSE-2: The step MUST mark as suggested the first option, in `options` order, whose
  `suggest` condition holds (a `when` query, which may use album facts, C-ALBUM-FACTS).
  With none, nothing is preselected.
- TAGS-CHOOSE-3: The step MUST open one choice review per album on that album's lane and send
  `review.requested`; other albums continue.
- TAGS-CHOOSE-3a: A choice MAY be decided while its run is still queued or running (other
  albums still busy): choose, skip and reject are then queued as a `choice_apply` job, which
  the profile's worker runs once the run pauses, since it runs one job at a time; the
  review is claimed meanwhile, so it can't be decided twice. Only a run that is gone or has
  finished refuses the decision (author, 2026-12-03: "run … is running; the choice can't be
  decided yet" on a big import).
- TAGS-CHOOSE-4: A choice review MUST show the album, the `show` fields (album facts too, e.g. `rf_items`), each option's label
  with a preview of its field changes, the suggestion preselected, and for `custom` an input
  per field typed by the backend's field type (lists as tag inputs).
  Amended 2026-12-21 by F-FIELD-SUGGEST. Custom text and list fields MUST suggest
  labels from all matching choice files in the profile, then existing album values.
  Suggestions come from the current profile even for saved reviews. Free entry
  stays allowed. Only submitting a decision can learn a rule. On single cards,
  Custom MUST start list fields empty and prefill text fields with their current values
  (B-231). Every choice card MUST append the original year to its album name as `Album (1979)`,
  using `original_year` when set, else `year`, and no year when neither is set (B-235).
  Group rows follow CHOICE-GROUPS-4. There is no step setting for the year.
  Search links continue to use the release year through the existing `{year}` placeholder.
- TAGS-CHOOSE-5: Deciding MUST be `POST /api/choices/{id}/decision {option | custom, values?,
  note?}`. The chosen option's actions (or the custom values, as `set` actions) MUST be proposed
  as one ChangeSet for the album and applied through the engine at once, journaled with the
  option's label as rationale.
- TAGS-CHOOSE-6: `skip` MUST leave the album unchanged and continue its lane; `reject` MUST
  follow `on_reject` (`stop` the album's lane or `continue`).
- TAGS-CHOOSE-7: With `when_single: auto`, an album with exactly one changing option and no
  `custom` MUST apply that option without review. Default `review`.
- TAGS-CHOOSE-14: With `when_none: skip`, an album for which no option changes anything MUST
  continue its lane without a review, even when the step has `custom` fields, and the step MUST
  log it. Default `review`: such an album still gets a review offering only `custom` (B-090;
  author, 2026-11-30). With no `custom` fields there is nothing to choose, and the album always
  continues.
- TAGS-CHOOSE-8: Options MAY come from a rules file (`options_from`), each rule giving a
  label, a beets query and actions. Rules are ranked by how many of the album's values in
  `rank_by` (a list field) they match; ties keep file order. A rule's `when` MAY be left
  out: such a rule is a known value, suggested in custom entry (TAGS-CHOOSE-4) and never
  ranked or offered (author, 2026-11-25).
- TAGS-CHOOSE-9: A rules file MAY set `fallback: {template: ...}`: for values no rule matches,
  each value's template result becomes an extra option label with the rule's actions
  interpolated (`{{ choice }}`). The backend provides `%genre_root{value}` (the top-level parent
  in beets lastgenre's bundled genre tree; the value itself when not in the tree).
  A rules file MAY set `fallback.only_labels: true` (default false, B-234). In this mode
  a fallback value becomes an option only if it exactly equals a rule label in the same
  file, including rules without `when`. With no options, default review offers Custom
  (with rule-label autocomplete) and Ask AI when configured. `when_none` retains its
  existing behavior. `offer_unchanged` and remembered choices keep their existing meaning;
  AI-SUGGEST-7 still treats no options or all fallback options as unsure.
- TAGS-CHOOSE-10: Rules files and the choices a person makes with `custom` MAY be remembered:
  with `learn: true`, a custom decision that names a value from `rank_by` with no rule appends
  a rule to the rules file (ruamel round trip, comments kept), shown in the decision response.
  With no such value, each custom value no rule sets yet MUST be appended as a known value
  (a rule without `when`), so a typed bucket joins the list (author, 2026-11-25).
  With `learn: true`, choosing a fallback option MUST also learn a rule labelled with the
  chosen value, matching the album's unmatched `rank_by` values exactly, through the same
  rule-writing and undo path as Custom (B-234). Group learning follows CHOICE-GROUPS-8.
- TAGS-CHOOSE-13: A choice step MAY set `known_name: <field>` and `known_name_option: <label>`.
  While the field has a value, the option with that label MUST always be offered, even when it
  changes nothing (its `actions` may be empty, the only option allowed to), marked with the name
  it remembers. Choosing it MUST add the field's value to the artist-name rules' `names`
  (C-ALBUM-FACTS ALBUM-FACTS-7; ruamel round trip, comments kept) and apply its actions. It is
  never applied without review (TAGS-CHOOSE-7). Later albums with that name are no longer
  flagged; the rules file can also be edited by hand. (Amended by the author, 2026-11-25: an
  ordinary option replaces the "This is one artist" button; the API's `known_name: true`
  still decides with that option.)
- TAGS-CHOOSE-11: The step's outputs: `choices` (per album: offered, suggested, chosen,
  decided_by), `changesets`.
- TAGS-CHOOSE-12: A Playwright test MUST cover choosing a non-suggested option, a custom value,
  and undoing the run.

## Interfaces
```python
class ChoiceOption(BaseModel, frozen=True):
    label: str
    suggest: Suggest | None = None       # when
    actions: list[Action]                # tag-script actions

class TagsChooseParams(BaseModel):
    query: str | None = None
    message: str | None = None           # beets template
    show: list[str] = []
    options: list[ChoiceOption] = []
    options_from: str | None = None      # rules file, relative to <profile>/rules/
    rank_by: str | None = None           # list field for rules ranking
    custom: list[str] = []               # fields offered for free entry
    when_single: Literal["review", "auto"] = "review"
    when_none: Literal["review", "skip"] = "review"
    on_reject: Literal["stop", "continue"] = "stop"
    learn: bool = False
```
Rules file:
```yaml
target: genres                 # what the actions set, for fallback
rules:
  - label: Rock
    when: 'subgenres::(?i)rock|punk|grunge'
    actions: [{ set: { genres: [Rock] } }]
fallback:
  template: "%genre_root{{{ value }}}"
  only_labels: true             # optional, default false (B-234)
  actions: [{ set: { genres: ["{{ choice }}"] } }]
```

As implemented (2026-11-23; `rifferr.steps.tags_choose`, `rifferr.choice_rules`, the
worker's `choice_apply` job):
- The review is a `ChoiceReview` (`rifferr.core.choices`) in the `choice_reviews` table. The
  engine emits `choice.requested` / `choice.resolved` (like `cover.requested`), not
  `review.requested`, whose data describes a review gate. Lanes hold on kind `choice`, so
  `review.needed` notifications include it.
- Each option is stored with its actions; the decision job runs them again on the album's
  current values, then proposes and applies the ChangeSet (source `tags.choose`, rationale
  "<label> (chosen in review)[: note]"). Custom values become `set` actions with the values
  made literal (`escape_template`), or `delete` for an empty value.
- `GET /api/choices/{id}` and `POST /api/choices/{id}/decision {decision: choose | skip |
  reject, option?, values?, known_name?, note?}`; `option: custom` takes `values`. A decision
  that doesn't fit the review (unknown option or field) is a 400 at once.
- `reject` with `on_reject: stop` ends the album's lane `rejected`.
- `query` is matched with album facts (the step's `when` can't see them). The step's default
  `apply` is `auto` (the choice was the review); with `when_single: auto` the only changing
  option is proposed through that policy.
- Rules options: a rule is offered when it matches at least one `rank_by` value (each value
  tried alone) and changes something; rules and fallback options are ranked together by
  their count, ties in file order. With no `suggest` match, the top-ranked rule is suggested.
  Rules files are data: `{{ value }}` / `{{ choice }}` are the only placeholders, not
  workflow interpolation. A path leaving `rules/` fails the step.
- `%genre_root` reads `beetsplug/lastgenre/genres-tree.yaml` as a file (importing the plugin
  needs `pylast`) and title-cases the root, as lastgenre writes genres by default.
- `learn` (TAGS-CHOOSE-10): a custom decision adds one rule labelled with the custom value of
  the rules file's `target`, whose query matches the album's unmatched `rank_by` values
  exactly (`rank_by::^v1$|^v2$`). It needs `options_from`, `rank_by`, `custom` and a
  `target`.
- `known_name_option` (TAGS-CHOOSE-13) may name an option, whose actions then apply; a label
  that names no option (the example's "Single artist") leaves the album unchanged. The name is
  added through `LibraryBackend.add_artist_name` to the file `rifferr.artist_names` names;
  that file must be writable. The button shows only when the field has a single value.
- The plugin API is `ctx.request_choice(ChoiceRequest)` (like `ctx.request_cover`).
- Not done: timeouts (open question 3).

The choice-review payload adds optional `original_year` alongside `year` (B-235). A pending
review created before the change remains readable, falling back to its `year` when no
original year is available. `fallback.only_labels` is a boolean (B-234).

Fallback learning and undo (2026-12-19, B-234; `rifferr.choice_rules`,
`rifferr.steps.choice_offers`):
- `only_labels` compares the template result with every rule label exactly (case too).
- A fallback option is one whose key starts with `f`. Choosing it with `learn: true` writes
  the same rule a Custom decision would, with the chosen label as the value; its list or text
  shape follows the option's own `set` action. Choosing an ordinary rule option learns nothing.
- Undo removes learned rules (author, 2026-12-19). The review stores the rules its decision
  added (`learned_rules`); undoing the run, or sending the album back to the step, removes
  each one that is still in the file unchanged, for Custom and fallback alike. A rule edited
  by hand since is kept. `append_rule` skips a rule the file already has unchanged, so a
  retried decision learns it once and undo never removes a rule the decision did not add.
- Rules sharing a label give one option, counting the `rank_by` values all of them match,
  with the first matching rule's key and actions. A learned rule repeats its bucket's
  label, which otherwise put the bucket on the card twice.

A Custom decision sends only the fields the reviewer edited (2026-12-19, B-231). An empty
value deletes the field (TAGS-CHOOSE-5), so an untouched list field, which now starts
empty, must not be sent. Custom with no edited field is refused ("custom needs values").

## Examples
Album kind (foobar-style):
```yaml
- id: album-kind
  uses: tags.choose
  with:
    query: "albumtypes::soundtrack|compilation , albumartists::.+;.+ , rf_joined_albumartist:1"
    known_name: albumartist
    known_name_option: Single artist
    show: [albumartist, albumartists, albumtypes]
    options:
      - label: Collaboration
        suggest: { when: "rf_share_multi_artist_tracks:51.." }
        actions: [{ set: { albumkind: collab, albumartist: "{{ vars.label_collab }}" } }]
      - label: Split
        suggest: { when: "rf_count_albumartists:2..4" }
        actions: [{ set: { albumkind: split, albumartist: "{{ vars.label_split }}" } }]
      - label: Soundtrack
        suggest: { when: "albumtypes:soundtrack" }
        actions: [{ set: { albumkind: soundtrack, albumartist: "{{ vars.label_soundtrack }}" } }]
      - label: Compilation
        actions: [{ set: { albumkind: compilation, albumartist: "{{ vars.label_compilation }}" } }]
    custom: [albumartist, albumartists, albumkind]
```

With `only_labels: true`, the example genres rules can offer `Electronic` when it is a
known bucket but cannot offer `Hip Hop` or `Blues` if those labels are absent. Selecting
Electronic as a fallback with learning enabled creates an exact-match rule for the
unmatched sub-genres. Custom starts with an empty genre tag input, but a custom album-name
input starts with the current name. Original year 1979 and reissue year 2020 displays
`Album (1979)`.

## Extensibility
Options are data. Plugin authors reuse the choice review from their own steps through
`ctx.request_choice(...)` (public step API, like `ctx.request_cover`). AI suggestions on a
choice review (`with.ai`, Ask AI, automatic when the rules are unsure) are specified in
F-AI-SUGGEST (Draft).

## Security & safety
Option actions are tag-script actions: no code runs. Custom values are validated and coerced
like tag-grid edits. Values render as text (REVIEW-QUEUE-17). Rules-file writes (`learn`) stay
inside `<profile>/rules/`.

## Non-goals
- Merging several steps' reviews into one card (author, 2026-11-23: separate cards).
- AI suggestions (S-AI-TAG).

- Listing every bucket as an option, mapping genre-tree roots to buckets, or adding a
  Clear button to list fields.

## Open questions
1. ~~Where do the individual album artists come from?~~ Resolved 2026-11-23 (author): from
   MusicBrainz's `albumartists` when it lists several; otherwise an album artist with a joiner
   (`rf_joined_albumartist`) always goes to review, its proposed `albumartists` split at the
   joiners and editable, with "This is one artist" (TAGS-CHOOSE-13) for names like "AC/DC".
2. ~~`albumartist_sort`?~~ Resolved 2026-11-23 (author): it becomes the label too.
3. Timeouts: should a choice review support `timeout`/`on_timeout` like `review`?

- B-235 (resolved by the author, 2026-12-18): keep the release year in search links.
  Display the original year on review cards (TAGS-CHOOSE-4).

## Tasks
- [x] Model, step and validation; FakeBackend tests per behavior
- [x] Choice store and decision job; API route; SSE events
- [x] Review card (radio options, previews, custom inputs)
- [x] Rules file, ranking, `%genre_root` (backends/beets) and `learn`
- [x] Playwright spec
- [x] Custom entry suggests the rules file's values; `when` optional; new values learned (TAGS-CHOOSE-4, -8, -10; 2026-11-25)
- [x] The remembering choice is an ordinary option; the button is gone (TAGS-CHOOSE-13; 2026-11-25)

- [x] B-234: implement/validate `only_labels`, enable it in the example genres.yaml,
  test allowed/filtered roots, no options, default false, remembers, and unsure AI.
- [x] B-234: learn on fallback selection and verify undo and exact unmatched-value matches.
- [x] B-231, B-235: test Custom list/text initial values, existing reviews, original/reissue/
  missing year, and `offer_unchanged`; regenerate schema and TS client.
