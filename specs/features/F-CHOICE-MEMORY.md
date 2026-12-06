# F-CHOICE-MEMORY: Remembered choices, current values and AI on group cards
Status: Implemented
Milestone: M5

## Context

Reviewing genre buckets by album artist (F-CHOICE-GROUPS) showed four gaps (author,
2026-12-04, Merle Haggard and The Strangers, 3 albums whose `genres` is already Country):

1. An option that changes nothing is not offered (`tags_choose.py`, TAGS-CHOOSE-1), so an
   album whose field already holds the right value has no option to confirm it. Its group
   card shows only Custom. The author reviews every genre bucket by hand (`when_none: skip`
   is not wanted), so confirming the current value must be one click.
2. A group card shows each album's AI suggestions but can't choose them, and can't ask the
   AI about the group as a whole (CHOICE-GROUPS-10).
3. Choosing a bucket for an artist is forgotten: the next album by that artist is asked from
   scratch (B-102).
4. Whether grouping is on is a per-browser setting (CHOICE-GROUPS-2); a workflow can't say
   that a step is best reviewed grouped.

Everything here is a general `tags.choose` capability, set per step in the workflow. The
reference workflow (`examples/workflows/main.yaml`, `genre-bucket`) is the first user.
Later steps still override a remembered choice: `holiday-check` runs after `genre-bucket`
and asks again about holiday albums.

## Behavior

### Current value
- CHOICE-MEMORY-1: A `tags.choose` step MAY set `offer_unchanged: true`. Then an option
  (listed, from a rules file, or remembered) whose actions would change nothing MUST still be
  offered, marked "current", instead of being left out. Choosing it MUST be an ordinary
  `choose` decision that produces no ChangeSet and continues the lane. Without the setting,
  options stay as TAGS-CHOOSE-1 says.
- CHOICE-MEMORY-2: With `offer_unchanged: true`, a "current" option MUST NOT be the only
  reason a review exists for `when_none: skip` (TAGS-CHOOSE-14): an album whose only options
  are "current" counts as one for which no option changes anything.

### Remembered choices
- CHOICE-MEMORY-3: A `tags.choose` step MAY set `remember: {file, by, when?}`. `file` is a
  YAML file under the profile's `rules/` folder (same path rules as `rules`, TAGS-CHOOSE
  security). `by` is an album field (default: the step's `group_by`). `when` is an optional
  beets query; albums that don't match it are neither remembered nor looked up. When `when`
  is unset it MUST default to the step's effective `group_when` (CHOICE-GROUPS-15), so the
  albums kept out of groups are also kept out of memory (amended 2026-12-04, approved by the
  author).
- CHOICE-MEMORY-4: When a review of an album matching `when` is decided with `choose`
  (one album or a group card), the step MUST add one to the count of `<by value>` →
  `<option label>` in `file` (custom values are recorded by their values) and move that
  entry last among the value's entries. Skip and reject record nothing. Undoing the decision
  MUST take the one back off (an entry at zero is removed). Writes go through ruamel.yaml
  (comments and order kept) and are journaled like `learn` writes.
- CHOICE-MEMORY-5: When a review is created for an album whose `by` value has entries, every
  remembered option MUST be offered, marked "remembered N of M" (e.g. Post Malone: "Hip Hop,
  remembered 5 of 6", "Country, remembered 1 of 6"). The most-counted one MUST be the
  suggestion (preselected), ahead of a "current" option, rule-ranked options and `suggest:`
  matches; on a tie, the one chosen
  most recently (last in the file) wins. It is only preselected: the review still waits for
  a person. A remembered label that is no longer an option is offered as a custom value.
- CHOICE-MEMORY-5a (author, 2026-12-05): When a review with `remember` is decided with
  `choose`, other unclaimed pending reviews in the same profile for the same `remember` file
  and `by` value (ignoring case) MUST be refreshed in place with the updated counts, total,
  and preselected favourite (including adding a newly remembered custom value as an option
  when `remember.field` is set), still waiting for a person.
- CHOICE-MEMORY-6: `by` values match exactly, ignoring case. The file is plain YAML that the
  person may edit or empty; a missing file means nothing is remembered.

### Group cards
- CHOICE-MEMORY-6a: A group card's options stay the union of every ticked album's offered
  options (CHOICE-GROUPS-5), now including "current" (CHOICE-MEMORY-1) and "remembered"
  (CHOICE-MEMORY-5) options, so each album's own preselected option is always on the card.
- CHOICE-MEMORY-6b: When the ticked albums' own suggestions (rules, remembered or AI) don't
  all agree, the group card MUST show a yellow warning at the top naming the options and how
  many albums suggest each ("2 suggest Hip Hop, 1 suggests Country"), next to the existing
  per-row notes (CHOICE-GROUPS-14).
- CHOICE-MEMORY-7: A group card MUST offer every ticked album's AI suggestions as choosable
  options, in their own "AI suggests" section, each saying how many ticked albums suggest it
  ("3 of 3"). Never preselected (AI-SUGGEST-15). Choosing one is decided per album as
  CHOICE-GROUPS says, with the AI rationale of AI-SUGGEST-6. This replaces the "MUST NOT send
  any AI request" part of CHOICE-GROUPS-10 together with -8.
- CHOICE-MEMORY-8: A group card of a step with `with.ai` MUST have **Ask AI for the group**.
  It sends the step's allowlisted fields (AI-SUGGEST-2) for up to 50 ticked albums, from any
  runs, in `choice.suggest_group` requests of at most 25 albums each, and stores the answer on each ticked review as an AI suggestion
  marked "for the group". The mode settings (AI-SUGGEST-7) never start it on their own.
- CHOICE-MEMORY-8a: With `remember` set, every `choice.suggest` request (one album or a group)
  MUST also send the album's remembered counts as context ("this album artist so far: Hip Hop
  5, Country 1"). This adds to the list AI-SUGGEST-2 allows; the task's `sends` names it.

### Rules page
- CHOICE-MEMORY-8b: The app MUST have a **Rules** page per profile (its own nav entry, not
  part of Settings), for the data files the profile's workflows use. It lists each file
  referenced by a `tags.choose` step (`rules`/`options_from`, `remember`) in the profile's
  workflows, and the beets config's `rifferr.artist_names` file, wherever it lives. Each file
  is titled with what uses it (e.g. "main / genre-bucket, in-place-tidy / genre-bucket";
  "known artist names: main / artist-names, main / album-kind"). Edits write the file through
  ruamel.yaml (comments and order kept). Nothing on the page is specific to genres or album
  artists. Settings keeps profile and app settings (providers, search links, AI).
- CHOICE-MEMORY-8c: A `remember` file MUST open in an editor listing each value with its
  labels and counts, where the person can change a label, change a count or remove an entry.
- CHOICE-MEMORY-8d: The known artist names editor (ALBUM-FACTS-7a) MUST move from Settings to
  the Rules page, unchanged otherwise. Rules files (`rules`/`options_from`) are listed
  read-only until their editor (B-173).

### Grouping default
- CHOICE-MEMORY-9: A `tags.choose` step MAY set `group_default: true`. The review tab's
  switch (CHOICE-GROUPS-2) MUST then start on for that step, unless this browser has saved a
  choice for the step, which wins. `?group=` in the URL wins over both.

### Reference workflow
- CHOICE-MEMORY-10: `examples/workflows/main.yaml` `genre-bucket` MUST set
  `offer_unchanged: true`, `group_default: true` and
  `remember: {file: artist-genres.yaml, by: albumartist, when: "^albumkind::."}`, so
  Split, Collaboration, Soundtrack and Compilation album artists are never remembered.
  `holiday-check` stays after it, unchanged.

## Interfaces

```python
class Remember(BaseModel, frozen=True):
    file: str                    # under rules/
    by: str | None = None        # default: group_by
    when: str | None = None      # beets query

class TagsChooseParams:          # additions
    offer_unchanged: bool = False
    remember: Remember | None = None
    group_default: bool = False
```

`ChoiceOffer` gains `current: bool` and `remembered: int` (the count). `ChoiceReview` gains
`remember`, `remembered` and `group_default`. CHOICE-MEMORY-8 is
`POST /api/choices/ai-suggest-group {ids, refresh}` (an AI job, one `choice.suggest_group`
request per 25 albums; `ChoiceAI.group` marks the stored answers). CHOICE-MEMORY-7:
`POST /api/choices/decisions` gains `ai_label`; each album whose own AI suggestions include
that label is decided as that suggestion (AI-SUGGEST-6). Rules page (CHOICE-MEMORY-8b, -8c):
`GET /api/profiles/{p}/rules` → `{files: [{kind, file, used_by, exists}],
artist_names_used_by}` (users are `tags.choose` steps naming the file, or setting
`known_name`); `GET`/`PUT /api/profiles/{p}/rules/remember?file=` reads and replaces one
`remember` file's entries, the `PUT` refused (409) when the file's `sha256` changed since the
`GET`.

`rules/artist-genres.yaml`:
```yaml
# Remembered genre-bucket choices by album artist (written by Rifferr; edit freely).
remembered:
  Merle Haggard: {Country: 20}
  Merle Haggard and The Strangers: {Country: 3}
  Post Malone: {Country: 1, Hip Hop: 5}   # last = most recent
```

## Examples

- Three Merle Haggard and The Strangers albums, `genres: Country`, grouped: the card offers
  "Country (current)" for all 3; choosing it makes no ChangeSets, continues the lanes and
  remembers Country for that artist.
- Next run, a fourth album by that artist with `genres: Rock`: "Country (remembered)" is
  preselected; Apply changes it to Country. Its Christmas album then gets a `holiday-check`
  card as before.

## Extensibility

All four settings are per step; nothing is specific to genres or album artists.

## Security & safety

The memory file lives under `rules/`, so a trusted workflow can't write outside the profile.
The group AI request sends only allowlisted fields and is subject to the provider's limits.

## Non-goals

- Remembering by more than one field; learning from decisions made outside `tags.choose`.
- Editing a rules file (the genre buckets themselves) in Settings: a separate spec (B-173),
  as it needs an editor for rule queries, not just labels and counts.
- The AI's prompt is unchanged: with `options_from` it already gets every bucket label (and
  each rule's `description`), returns up to `max_suggestions` ranked suggestions with a
  confidence each, and may suggest a new bucket (`allow_new`); `genre-guidance.md` says to
  prefer an existing one.

## Open questions

- Resolved 2026-12-04 (author): most-counted wins, all remembered options are offered with
  counts and the most-counted is always preselected; up to 50 albums per group (25 per
  request); group cards warn on disagreeing suggestions. Automatic AI suggestions
  (AI-SUGGEST-7) stay one request per album at review creation, so unattended per-album
  runs are unchanged; only the group button batches.
- Memory and rules files stay files in the profile's `rules/` folder, next to the workflow
  that names them; Settings only edits them. Trust covers workflow text only (B-020), so a
  new bucket or count needs no re-trust. Moving a workflow with its files to another
  instance: B-174.

## Tasks

- [x] Author approves
- [x] TAGS-CHOOSE: `offer_unchanged`, `remember`, `group_default`; tests per behavior
- [x] Group card: AI suggestions as options, disagreement warning, Ask AI for the group;
      Playwright
- [x] Rules page: file list, remember editor, known artist names moved from Settings;
      Playwright; amend ALBUM-FACTS-7a to point here
- [x] main.yaml `genre-bucket` settings; docs/coverage.md row 14
- [x] B-102 done
