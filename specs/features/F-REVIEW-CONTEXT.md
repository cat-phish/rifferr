# F-REVIEW-CONTEXT: Why a ChangeSet was proposed, and the album it is about
Status: Implemented
Milestone: M5

## Context
A review-queue card shows each change as field, "step saw", proposed and now, plus a
rationale. For a `tags.script` ChangeSet the rationale is only the script file's name
(`tags.script likely-type.yaml`), and the action name sits under the field
(`likely-single`). To judge "is this really a single?" the reviewer needs the album's size
and length, its track list, and the values that made the rule fire. Today they must open
the album elsewhere. (Author, 2026-12-03, on the `suffixes/likely-type` queue.)

Three general capabilities, none specific to the likely-type script (non-negotiable 1):
1. **Why it fired**: each condition of the `when:` query of the action that proposed a
   change, with the album's value and whether it matched.
2. **`show:` on `tags.script`**: extra read-only fields the workflow author picks, the
   shape `library.move`, `tags.choose` and `review` already use (LIBRARY-MOVE-17,
   REVIEW-1). The ChangeSet already carries `show` (`ChangeSet.show: ShowFields`).
3. **Track list**: the album's tracks, expandable on the card.

Architecture: §5 (ChangeSets), §6 (review queue), §8 (backend protocol: query evaluation is
a backend job, so explaining a query is too).

## Behavior
- REVIEW-CONTEXT-1: When a `tags.script` action with a `when:` query proposes a change to
  an album, the ChangeSet MUST record, per action that contributed a change, the action's
  name and its conditions: for each term of the query, the term as written (after
  `{{ }}` interpolation), the field(s) it reads, the album's value of each field at
  proposal time, and whether the term matched. A negated term (`^albumtype:ep`) records
  the value and "matched" for the term as a whole (true when the album is *not* an EP).
- REVIEW-CONTEXT-2: Splitting a query into terms and testing each MUST use the library
  backend (a new `LibraryBackend.explain_query(query, album) -> list[QueryTerm]`), so the
  terms follow beets' own query parser (`beets.library.parse_query_string`), including
  `,` (or) and `^` (not). The engine, steps and UI MUST NOT parse beets queries. FakeBackend
  implements it for its own query subset.
- REVIEW-CONTEXT-3: A term that is an OR (`a , b`) MUST be recorded as one term with its
  alternatives' fields and values; a term whose field the album lacks records the value as
  missing. Explaining a query MUST NOT change anything and MUST NOT fail the step: on any
  error the ChangeSet records no conditions and the step logs a warning.
- REVIEW-CONTEXT-4: The review card MUST show the recorded conditions in a "Why" line under
  the rationale, per action: each term as beets parsed it, then the album's value(s):
  `likely-single: rf_items:..3 → 3 · rf_length:..1199 → 7:12 · ^albumtype:ep → 7", 45 RPM`.
  The UI never parses the query (REVIEW-CONTEXT-2), so it doesn't restate ranges or
  negations; a missing value reads "(missing)". (Changed while implementing, 2026-12-04:
  the first draft showed `rf_items 3 (..3)`, which needs the UI to parse terms.) A term that did not match (an
  OR alternative, or a ChangeSet from an older run being re-read) is shown dimmed.
- REVIEW-CONTEXT-5: `tags.script` MUST accept `with: show:` as either a list of album fields
  or `{album: [...], item: [...]}` (the LIBRARY-MOVE-17 shape), and stamp it on every
  ChangeSet it proposes (`ChangeSet.show`). Unknown field names are not an error: the card
  shows them as missing, like LIBRARY-MOVE-17.
- REVIEW-CONTEXT-6: The review card MUST show the `show` album fields as a read-only
  "Album" line (`field value · field value`) with the album's *current* values, fetched
  with the existing current-values read (`GET /api/changesets/{id}/current`, extended to
  return them with `kinds`, the display kind of each shown, `show.item`, `why` field and
  `length`, from `LibraryBackend.field_kinds`). Values are formatted by field type: a length in seconds (beets' `length`,
  and album facts declared as a duration, see Open questions) as `m:ss` or `h:mm:ss`; a
  list joined with `; `.
- REVIEW-CONTEXT-7: Every album ChangeSet card MUST have a collapsed "Tracks (N, total
  length)" section, whatever its step type. Expanding it MUST list the album's current
  tracks in disc and track order: `disc-track` (or `track` on a single disc), title,
  length (`m:ss`), plus the `show.item` fields. The tracks MUST be fetched only when
  expanded, through one read-only route,
  `GET /api/changesets/{id}/tracks` → `{items: [{id, disc, track, title, length,
  fields: {...}}], total_length}`, answered by the profile's worker; it writes nothing.
  At most 500 tracks are returned, with `truncated: true` beyond that.
- REVIEW-CONTEXT-8: An album removed from the library since the proposal MUST show
  "Album no longer in the library" in place of the Album line and track list, not an
  error.
- REVIEW-CONTEXT-9: The conditions, `show` and track list MUST also appear where the same
  ChangeSet is shown on the run page's review tab (the shared ChangeSet card component).
  (The run page links to the review queue; the queue's card is the only ChangeSet card.)
- REVIEW-CONTEXT-10 (added 2026-12-04): A `tags.choose` review's `show` fields MUST use the
  same duration display (`ChoiceReview.shown_kinds`), so `rf_length` reads `m:ss` there
  too.

## Interfaces
```python
# core/changeset.py
class QueryTerm(BaseModel, frozen=True):
    term: str                         # as written, e.g. "rf_items:..3", "^albumtype:ep"
    fields: list[FieldName]           # fields it reads (several for an OR or a bare word)
    values: dict[FieldName, JsonValue | None]   # album values at proposal; None = missing
    matched: bool

class ActionWhy(BaseModel, frozen=True):
    action: str                       # tag-script action name
    query: str                        # the interpolated `when:`
    terms: list[QueryTerm]

class ChangeSet(BaseModel):
    ...
    why: list[ActionWhy] = []         # REVIEW-CONTEXT-1; empty for other sources

# backends/base.py
def explain_query(self, query: str, album: AlbumSnapshot) -> list[QueryTerm]: ...
```
```yaml
# a tags.script step with context fields
- id: likely-type
  uses: tags.script
  apply: review
  with:
    script: likely-type.yaml
    show: [rf_items, rf_length, media, albumdisambig, label, catalognum, path]
```
API:
- `GET /api/changesets/{id}/current` gains `show: {field: value}` for `ChangeSet.show.album`.
- `GET /api/changesets/{id}/tracks` (new, read-only, REVIEW-CONTEXT-7).

UI states of the card's context area: no `why` and no `show` (only the Tracks toggle);
Why line; Album line; Tracks collapsed / loading / list / truncated note / album gone.

## Examples
`suffixes/likely-type` with `single_max_tracks: 3`, `single_max_seconds: 1199`, album
"Zounds - Can't Cheat Karma / War / Subvert", 3 tracks, 7:41, `albumtype: 7", 45 RPM`:
```
tags.script likely-type.yaml
Why  likely-single: rf_items 3 (..3) · rf_length 7:41 (..1199) ·
     albumtype "7", 45 RPM" (not ep) · albumtype "7", 45 RPM" (not single)
Album  rf_items 3 · rf_length 7:41 · media Vinyl · label Rough Trade · catalognum RT 011
▸ Tracks (3, 7:41)
     1. Can't Cheat Karma   2:39
     2. War                 2:31
     3. Subvert             2:31
```
A ChangeSet from `ai.tag` or a manual edit has no Why line; it still has Tracks.

## Extensibility
- Any step type may fill `why` through `ctx.propose(..., why=...)`; tags.script is the
  first user. Other backends implement `explain_query` for their own query language.
- Workflow authors choose `show` per step; nothing about which fields matter is built in.

## Security & safety
- All three are reads. The tracks route is a GET behind the usual auth and host checks; it
  returns tag values only, never file contents. Paths appear only if the author lists
  `path` in `show`.
- `why` values are stored with the ChangeSet like `targets` values (same redaction rules).

## Non-goals
- Editing values from the context area (the tag grid and `edit: true` gates do that).
- Explaining `if:` templates (`%ifgreater{...}`); only `when:` queries are explained.
- Showing conditions for ChangeSets proposed before this feature (they have no `why`).

## Open questions
1. ~~Duration formatting needs to know which fields are lengths.~~ The built-in fact
   `rf_length` is a duration (`core.facts.DURATION_FACTS`), reported by `field_kinds` like
   beets' `length`; user facts are counts (author approved the proposal, 2026-12-04).
2. ~~Should `show` become a common step option (any step that proposes ChangeSets), instead
   of a `tags.script` parameter? Proposed: `tags.script` only now, as the other step types
   already have their own `show`.~~ `tags.script` only (approved proposal, 2026-12-04).
3. ~~Should the Tracks section open by default when the album has 6 tracks or fewer?
   Proposed: no, always collapsed, to keep long queues short.~~ Always collapsed
   (approved proposal, 2026-12-04).

## Tasks
- [x] `QueryTerm`, `ActionWhy`, `ChangeSet.why`; `explain_query` in the protocol, beets and
      fake backends, with beets contract tests (AND, OR, `^`, ranges, missing field).
- [x] tags.script: record `why` per contributing action; `with: show`.
- [x] `/current` returns `show` values; new `/tracks` route; worker handlers.
- [x] Shared ChangeSet card: Why line, Album line, Tracks section; duration formatting.
- [x] `examples/workflows/release-suffixes.yaml`: `show:` on `likely-live` (`likely-type`
      became a `tags.choose` step with its own `show`, 2026-12-04).
- [x] Regenerate schemas and the TS client; Playwright test for the card's context area.
