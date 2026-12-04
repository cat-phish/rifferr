# F-UNDO-STEP: Take back a review decision, or send an album back to an earlier step
Status: Approved
Milestone: M5

## Context
A wrong click in the review queue can't be taken back from the queue. The author applied
Collaboration to a group of three "Merle Haggard And The Strangers" albums at `album-kind`
when it should have been One artist (2026-12-04). What exists:
- send back (C-LANES LANES-17) moves a waiting album to an earlier `review` gate only, and
  keeps every change already applied;
- retry (F-LANE-RETRY) runs a failed album again from the step that failed;
- undo of one journal entry (C-JOURNAL JOURNAL-4, `POST /api/profiles/{p}/journal/{id}/undo`)
  and of a whole run (DASHBOARD-7), neither tied to a step of one album.

Author's decisions (2026-12-04): undoing a step reverts that step's changes and every later
step's changes for the album, then the album waits at that step again with a fresh card;
"undo last" is a button for the latest decision plus a list of the last 10; and "Start this
album over" sends the album back to the beginning of the pipeline.

Architecture: §4 (runs, lanes), §5 (ChangeSets, journal; undo is the journal's, never a side
write), §6 (review queue).

## Behavior
- UNDO-STEP-1: `POST /api/runs/{run_id}/lanes/{album_id}/reopen {to_step}` MUST revert,
  newest first, every applied journal entry of that run whose ChangeSet targets the album or
  its items and whose `step_id` is `to_step` or a step after it in the run's step order,
  file moves included, through the existing undo (C-JOURNAL; each undo is its own journal
  entry with `undo_of`). Then the lane's position MUST become `to_step`, its holds and
  pending reviews of that step and later ones closed (`resolved_by: reopen:<step>`), and the
  step runs again for that album only (a choice step makes a new card). Other lanes are
  untouched.
- UNDO-STEP-2: Reopen MUST be allowed for a lane that is waiting, done or rejected, in a run
  that is waiting for review or finished (a finished run is queued again, as F-LANE-RETRY
  requeues it); `409` while the run is queued or running, or for a failed lane (use retry).
  `to_step` MUST be a step the lane has passed or is held at, not the import step; else
  `400`.
- UNDO-STEP-3: If any entry can't be undone cleanly (a field changed since, C-JOURNAL
  conflicts), reopen MUST stop before moving the lane, report the conflicts, and offer to
  undo anyway (`force`, as JOURNAL-5) — never move a lane whose changes are half reverted.
- UNDO-STEP-4: The run page's album row and every review card MUST have an "Undo from here…"
  menu listing the steps the album passed (newest last). Choosing one opens a confirm dialog
  naming the changes that will be reverted (count per step) and the step the album will wait
  at.
- UNDO-STEP-5: The same menu MUST start with "Start this album over": reopen at the first
  step after the step that imported the album, so everything the run did to it after the
  import is reverted and the import is kept. Re-importing stays with run undo (DASHBOARD-7).
- UNDO-STEP-6: Each review decision (ChangeSet accept/reject, choice, group choice, gate,
  cover, move, cleanup) MUST be logged when it is queued: `{id, profile, kind, run_id,
  album_ids, step_id, label, by, at}` in a `decisions` table. `GET
  /api/decisions?profile=&limit=10` lists the newest first, each with `undoable` and, when
  not, `why` (run running, already reopened, lane gone).
- UNDO-STEP-7: The header MUST show "Undo <label>" for the newest undoable decision of the
  current profile, with a menu of the last 10. Undoing one reopens each of its albums at its
  step (UNDO-STEP-1); a group decision is one entry with all its albums. The button
  confirms in one click (the dialog lists the albums), and the review queue refreshes.
- UNDO-STEP-8: Import decisions (F-IMPORT-UI) are logged but not undoable here: reopening at
  the import step would mean importing again. Their entry says "use Undo this run".
- UNDO-STEP-9: A Playwright test MUST cover: choose an option on a choice card, undo it from
  the header, find the card again with the field restored, then "Start this album over"
  from the run page.

## Interfaces
```python
class ReopenBody(BaseModel):
    to_step: str
    force: bool = False            # UNDO-STEP-3

class ReopenResult(BaseModel):
    lane: LaneOut
    reverted: int                  # journal entries undone
    conflicts: list[Conflict] = []  # when it stopped (no force)

class DecisionLogEntry(BaseModel):
    id: str; profile: str
    kind: Literal["changeset", "choice", "gate", "cover", "move", "cleanup", "import"]
    run_id: str; album_ids: list[str]; step_id: str
    label: str                     # "Collaboration on 3 albums", "Accept likely-type"
    by: str | None; at: datetime
    undoable: bool; why: str | None = None
```
Routes: `POST /api/runs/{run_id}/lanes/{album_id}/reopen`, `GET /api/decisions`,
`POST /api/decisions/{id}/undo` (reopens each album; same `force`).

## Examples
`album-kind` group of 3 albums, Collaboration applied, lanes now waiting at `genre-bucket`.
Header: "Undo Collaboration on 3 albums". Undo: the 3 album-kind ChangeSets are reverted
(albumartist "Collaboration" → "Merle Haggard And The Strangers", albumkind cleared), the 3
genre-bucket cards close, and 3 album-kind cards appear again.

"Start this album over" on an album at `final-write`: every tag change since `import` is
reverted; the album runs again from `to-staging`.

## Extensibility
Any step's changes are reverted the same way (they are all journal entries). A step whose
effects aren't in the journal (`beets.command`, `shell` without `emits: changes`) can't be
undone; reopening past it MUST say so in the confirm dialog ("not undone: <step>").

## Security & safety
Only reverts what the journal recorded; files are moved back only by recorded moves (never
deleted, JOURNAL rules). Same auth and Origin checks as other mutating routes.

## Non-goals
- Undoing the import itself (DASHBOARD-7 run undo does that).
- Redo.
- Undo across runs (a decision belongs to one run).

## Open questions
1. A remembered artist name (TAGS-CHOOSE-13 One artist) or a learned rule (TAGS-CHOOSE-10):
   should undoing that decision also remove the name or rule? Proposed: no, but the confirm
   dialog names it and links Settings → Known artist names (ALBUM-FACTS-7a).

## Tasks
- [ ] Reopen: journal entries per album and step; undo; lane reset; requeue finished runs
- [ ] Route, conflicts and `force`; tests per behavior
- [ ] Decisions log table, writes at every decision route, `GET /api/decisions`, undo route
- [ ] UI: "Undo from here…" and "Start this album over" on run page rows and review cards
- [ ] UI: header undo button and menu
- [ ] Regenerate schemas and the TS client; Playwright (UNDO-STEP-9)

Proposed with this spec, tracked here (2026-12-04):
- [x] F-CHOICE-GROUPS CHOICE-GROUPS-14: flag albums whose suggestion differs from the
      group's; Vitest
- [x] C-ALBUM-FACTS ALBUM-FACTS-7a: Known artist names in Settings (list, add, remove);
      beets contract test (comments kept); API and Vitest tests
