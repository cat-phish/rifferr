# F-EDITION-RENAMES: Edition review during imports and rename on move conflict
Status: Implemented
Milestone: M5

## Context
Architecture §2a (lanes and review), §3 (steps), §8 (backend). An import kept alongside
another edition can reach the staging move with the same album title. The duplicate
card's suffix boxes are easy to miss and the separate manual `library.editions` workflow
runs only when asked. A destination-folder conflict then requires leaving the review
queue to rename an album and move it by hand (B-227, B-225).

The author settled the following workflow and conflict-card changes on 2026-12-20.
They extend S-LIBRARY-EDITIONS, amend EDITION-COMPARE-10 .. -12 and LIBRARY-MOVE-5a,
-20, -20a, and add a review kind to F-REVIEW-QUEUE using F-SEARCH-LINKS.

Approved by the author on 2026-12-20.

## Behavior
### Edition review before moving an imported album
- EDITION-RENAMES-1: `library.editions` MUST accept `with.scope: library|run`,
  defaulting to `library` (all existing manual behavior of S-LIBRARY-EDITIONS).
  In run scope it MUST examine the run's albums with the step's exact or loose matching
  rules (LIBRARY-EDITIONS-1, -7) against albums already in the profile's library.
  Every run album with at least one other library album in its duplicate group gets
  a card, whether or not the import asked Keep both. An album with no other library
  copy passes through. The library-scope query and group limit do not truncate the
  run-scope check.
- EDITION-RENAMES-2: Run scope MUST always open an Edition review for each matching
  run album, even when the rules are sure or only a possible duplicate is found
  (LIBRARY-EDITIONS-8). It holds only that album's lane, persists the comparison and
  suffix choices across restart, and sends `review.needed` as other review items do.
  If comparison fails, show the error on the card. If the review cannot be opened,
  end that lane as failed even under `on_error: skip` or `continue` (LANES-10).
  `apply: auto` is invalid in run scope. Other lanes continue.
- EDITION-RENAMES-3: The card MUST reuse the duplicate card's Edition panel
  (EDITION-COMPARE-4, -7, -10), with each copy's signals and evidence, Compare again,
  Ask AI, and an editable suffix box per copy, including each library copy. Prefill
  from the AI label if present, else the rules' suggested suffix, unless -4 provides
  stored suffixes. Automatic AI comparison follows the existing `with.ai` modes
  (LIBRARY-EDITIONS-4). The card shows artist and release search links for each copy
  using the current profile's lists in F-SEARCH-LINKS, with the same field
  interpolation and safe URL handling.
- EDITION-RENAMES-4: Keep both keeps its suffix inputs. If the stored workflow has
  a later `library.editions` step with `scope: run` after the import step, Keep both
  MUST save the supplied suffixes with the imported album for prefilling its Edition
  review. Even an explicitly empty stored suffix is preserved. In this case it MUST
  omit EDITION-COMPARE-11's separate proposals. Without that later step, Keep both
  and its rename proposals behave as EDITION-COMPARE-11 today. (Amended 2026-12-22: only
  suffixes that differ from the card's own suggestion are saved, that is boxes the person
  typed in or cleared. An untouched suggestion is not saved, so the review's verdict,
  Compare again and Ask AI fill that copy's box.)
- EDITION-RENAMES-5: The card MUST offer Apply renames, Keep names and Fail album.
  Apply renames accepts the non-empty suffixes, with a suffix already at the end
  of a title producing no further change. Empty suffix boxes leave those copies
  alone. The new album's title change is applied immediately through a journaled
  ChangeSet, before the next step plans a move. Renames of existing library copies
  are queued as pending library renames attached to the lane (-6). Keep names
  continues with no renames, and Fail album fails that lane.
- EDITION-RENAMES-6: In run scope the step MUST name a later `library.move` step
  with `move_with`, using the same step-id convention as ARTIST-VARIANTS-12a, -12h.
  Missing, earlier or non-move targets are workflow validation errors. Each
  pending edition rename records its library album id and expected title, new title
  and named move step. The review explains when the existing copies will move.
  Accepting the new album's title ChangeSet and saving pending renames MUST be one
  consistent review decision. Rejecting, cancelling or failing the lane before the move,
  or sending it back to or before the edition review, drops the pending rename. Its
  library copy stays untouched.
- EDITION-RENAMES-7: The named move MUST execute pending edition renames using the
  LIBRARY-MOVE-20, -20a pattern. Replan them from the current library. The move review
  MUST show the yellow "renames library" badge and warning with the renamed albums,
  their old and new titles and folders, and require individual confirmation (exclude
  those cards from bulk moves). A conflict such as a changed title, destination collision,
  a copy outside the library directory or a copy with an unfinished lane in another
  run disables accepting the move and names the album and reason. On accepting,
  apply the existing copies' title ChangeSets and folder moves together with the
  run album's move, through the journal as one decision. When the run album is
  already in place, the rename-only case of LIBRARY-MOVE-20a applies. Undo restores
  the library copies' tags and folders as one unit. AI-derived suffixes keep their
  review/provenance, and never apply on their own.
- EDITION-RENAMES-8: The main example workflow MUST add a run-scoped
  `library.editions` step before `to-staging` using `move_with: final-move`.
  The existing manual editions-check workflow keeps its library scope.

### Rename and retry on a move conflict
- EDITION-RENAMES-9: A move conflict card (LIBRARY-MOVE-5a) MUST offer
  "Rename this album and retry", with a text input prefilled with the run album's
  current `album` value. When the conflicting destination belongs to another library
  album, also offer "Rename the album in the way and retry" with that album's
  current title. The latter action is available only if the backend can identify
  the owning library album in this profile, all its files are inside the stored
  move step's resolved directory, and no active run lane is working on that album.
  Otherwise show only the first rename action and a reason for the unavailable
  action. Existing Retry and Fail actions stay.
- EDITION-RENAMES-10: The retry decision API MUST accept an optional rename
  (`{album_id, album}`, Interfaces). Validate that the target is one of the card's
  eligible albums, the request is for a pending item and the worker has rechecked
  its title and eligibility, including the guards in -9. Existing conflict and
  busy checks apply. On "Rename this album and retry", apply its album-title
  ChangeSet through the journal, then replan and retry the original move with the
  stored step settings. The button is the review decision, so there is no extra
  tag or move review.
- EDITION-RENAMES-11: On "Rename the album in the way and retry", the decision
  MUST journal and apply the blocking album's title change and folder move together
  using the conflict step's stored path, directory and artifact settings
  (including `art_in_subfolders`), without stamping the blocking album. Plan and
  check its new destination before applying. After that move succeeds, retry the
  original move as LIBRARY-MOVE-5a does. A failed check or incomplete blocking
  album move must not cause the original move to proceed. All applied changes
  belong to the run's journal so Undo this run reverses both renames and moves
  subject to the existing undo conflict checks.
- EDITION-RENAMES-12: If the original move still conflicts after either rename,
  the card MUST stay pending with updated conflicts and current titles as in
  LIBRARY-MOVE-5a. The journaled rename stays applied and undoable. If the new
  title equals another album's, normal backend path rules (including `%aunique`
  where configured) determine whether folders conflict. There is no separate
  title-uniqueness check.

## Interfaces
```yaml
- id: editions
  uses: library.editions
  apply: review
  with:
    scope: run
    match: loose
    move_with: final-move
```

`EditionReview` persists the run, step, subject album, library album ids, comparison,
search links or the data to resolve them at serve time, and prefilled suffixes.
Follow the same pending/claimed/resolved and queued worker job convention as the
existing interactive review kinds. The review queue and pipeline include the `edition` kind.
- `GET /api/editions/{id}` returns the edition review.
- `POST /api/editions/{id}/decision {decision: apply|keep|fail, suffixes?}` queues
  Apply renames, Keep names or Fail album. The suffix map is keyed by the card's
  copies, as EDITION-COMPARE-11. Refuse ids outside the review and decisions on
  resolved or claimed items.
- `POST /api/editions/{id}/compare {source: rules|ai}` queues Compare again or Ask AI
  on a pending review, using the shared edition comparison and AI task.

The pending library rename representation gains album-title renames alongside the
artist-variant renames, with the named move step.

```json
{
  "decision": "retry",
  "rename": {"album_id": "412", "album": "O Brother, Where Art Thou? (Deluxe)"}
}
```

`POST /api/move-conflicts/{id}/decision` continues accepting retry or fail without
rename. Rename is valid only with retry. The response remains 202 with job id for
retry and the existing fail response. The card data includes the current album titles
and the blocking album's eligibility or reason.

## Examples
A run imports a deluxe copy of an album with a standard copy already in the library.
An Edition review shows both copies. The user accepts a suffix on the imported
album and it reaches staging with the suffixed title. If the existing copy was
the deluxe one instead, its rename waits with the lane for final-move, where the
review warns that the existing library folder will also change. Cancelling before
final-move leaves that copy alone.

If a move is blocked by an existing standard album and the user changes that
blocking album's title in the conflict card, its folder moves under the kept
folder rules. The original move is tried again. If another file still blocks it,
the card shows the remaining conflict and keeps the blocking album's rename
available for undo.

## Extensibility
The existing edition rules decide matching, signals and suffix format. The workflow
chooses when to ask and which later move carries pending renames. Title and path
planning use the public backend and step APIs.

## Security & safety
Every rename or move goes through ChangeSets and the engine journal. AI suggestions
always have human review. Move decisions validate album ids using the review's own
profile and current library state, with no client-supplied file paths. The existing
protection against overwrites, stale values, concurrent lanes and directory escapes
applies to both albums. Mutating routes retain F-SECURITY's authorization and JSON
checks.

## Non-goals
- Automatic edition naming without review or changes to manual library-scope behavior.
- Editing fields other than album, or a new edition field or rules-file format.
- Merging or deleting edition copies.

## Open questions
None from the 2026-12-20 grill. The `move_with` parameter reuses the explicit
move-step reference from artist variants, allowing workflows to name their own
final library move.

## Tasks
- [x] Run-scope matching, lane review and Keep both prefill, including restart,
      multiple copies, no match, possible duplicates and no double suffix
      (EDITION-RENAMES-1 .. -4).
- [x] Review card, shared comparison/AI controls, links, decision jobs and title
      ChangeSets (EDITION-RENAMES-3 .. -5).
- [x] Pending title renames, validation, move review warning and individual
      confirmation, conflict/replan and grouped journal/undo (EDITION-RENAMES-6, -7).
- [x] Main example workflow, coverage if applicable and workflow validation
      (EDITION-RENAMES-8).
- [x] Conflict-card rename actions, server-side guard and journaled retry semantics
      (EDITION-RENAMES-9 .. -12), including stale/active/outside targets, remaining
      conflicts and undo.
- [x] Regenerate step schemas and API types. Playwright: edition review and later
      move, plus rename and retry from a move conflict.
- [x] Sync amended S-LIBRARY-EDITIONS, F-EDITION-COMPARE, S-LIBRARY-MOVE,
      F-REVIEW-QUEUE and F-SEARCH-LINKS behavior descriptions.
