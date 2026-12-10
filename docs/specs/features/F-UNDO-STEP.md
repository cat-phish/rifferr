# F-UNDO-STEP: Take back a review decision, or send an album back to an earlier step
Status: Implemented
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
  *Built (2026-12-04):* the reopen job stops at the first conflict and fails with the
  undo report; entries undone before it stay undone (as JOURNAL-6), the lane doesn't move,
  and reopening again goes on from there. `force` covers moved files only, as in
  `engine/undo.py`; a field conflict is fixed by hand first.
  *Built (2026-12-05):* both send-back dialogs wait for their jobs' `job.finished` events,
  list each album that stopped and why, and offer "Send back anyway" for albums stopped by
  changed files, which queues them again with `force` (`POST /api/reopen` takes `force` too).
- UNDO-STEP-4: The run page's album row and every review card MUST have an "Undo from here…"
  menu listing the steps the album passed (newest last). Choosing one opens a confirm dialog
  naming the changes that will be reverted (count per step) and the step the album will wait
  at. *Built:* the dialog names the album and step and says every change from that step on
  is undone; no count per step yet.
- UNDO-STEP-5: The same menu MUST start with "Start this album over": reopen at the first
  step after the step that imported the album, so everything the run did to it after the
  import is reverted and the import is kept. Re-importing stays with run undo (DASHBOARD-7).
  *Built:* the first per-album step the album reached (run-level steps such as the import
  can't be reopened by album), so no import step is named in code.
- UNDO-STEP-6: Each review decision (ChangeSet accept/reject, choice, group choice, gate,
  cover, move, import) MUST be logged when it is queued: `{id, profile, kind, run_id,
  album_ids, step_id, label, by, at}` in a `decisions` table. `GET
  /api/decisions?profile=&limit=10` lists the newest first, each with `undoable` and, when
  not, `why` (run running, already reopened, lane gone).
- UNDO-STEP-7: The header MUST show "Undo <label>" for the newest undoable decision of the
  current profile, with a menu of the last 10. Undoing one reopens each of its albums at its
  step (UNDO-STEP-1); a group decision is one entry with all its albums. The button
  confirms in one click (the dialog lists the albums), and the review queue refreshes.
  *Built:* one click, no dialog; the button's tooltip and each menu entry name the albums.
  A group decision is the per-album decisions of one kind, step, label and decider made
  within 10 s.
- UNDO-STEP-8: Import decisions (F-IMPORT-UI) are logged but not undoable here: reopening at
  the import step would mean importing again. Their entry says "use Undo this run".
- UNDO-STEP-9: A Playwright test MUST cover: choose an option on a choice card, undo it from
  the header, find the card again with the field restored, then "Start this album over"
  from the run page. *Built:* "Start this album over" from the review card's menu (same
  component as the run page).
- UNDO-STEP-10 (author, 2026-12-04): Undo and reopen jobs MUST be claimed before every
  other queued job of the profile (runs, decisions), oldest first among themselves. A job
  already running isn't interrupted: an undo waits for it to finish or pause.

### Added 2026-12-04, approved by the author: many albums at once
UNDO-STEP-11 .. -15 extend -1 .. -10. The author asked to send everything
waiting at a step (e.g. the whole genre bucket) back at once.

- UNDO-STEP-11: `POST /api/reopen {albums: [{run_id, album_id}], to_step | start_over:
  true}` MUST check every album as UNDO-STEP-2 and queue one reopen job per album that
  passes (UNDO-STEP-1, -10). With `start_over`, each album goes to its own first per-album
  step (UNDO-STEP-5), so albums of different runs or workflows can go together. It returns
  `{jobs, skipped: [{run_id, album_id, label, reason}]}`; one album's problem never stops
  the others. Max 500 albums.
- UNDO-STEP-12: A group card (F-CHOICE-GROUPS) MUST have the same "Undo from here…" menu
  as a single card, for all of the group's albums: "Start these N albums over" first, then
  the steps every album of the group passed. The confirm dialog lists the albums. *Built:*
  the menu covers the group's ticked albums (all of them unless some were unticked).
- UNDO-STEP-13: The run page's album table MUST get a tick box per album and a "select all"
  box. With any ticked, a bar offers "Send N back to <step>…" (steps every ticked album
  passed) and "Start N over". Albums that can't be reopened (failed, running, holding a
  gate) can't be ticked; a tooltip says why.
- UNDO-STEP-14: The Pipeline page's step column (e.g. "genre-bucket: 40 waiting") MUST
  offer "Send all N back to…" and "Start all N over", using UNDO-STEP-11 on every album
  waiting at that step for that workflow, across runs.
- UNDO-STEP-15: The header undo button MUST always show while a profile is selected;
  with nothing to undo it is disabled and says "Nothing to undo yet" (today it is hidden,
  which reads as missing).
- UNDO-STEP-16 (author, 2026-12-04; builds the Extensibility rule below): a step type MAY
  declare `changes_outside_journal` (True, or a function of its `with:`). `beets.command`,
  `files.cleanup` and `shell` without `emits: changes` do. The reopen targets
  (`not_undone` per step) and the bulk check (`not_undone` per step and `start_over`)
  MUST list such steps from the target step on, and every confirm dialog MUST show "Not
  undone, and run again: <steps>". Unknown step types count as such steps.
- UNDO-STEP-17 (author, 2026-12-04, B-176): reopen (UNDO-STEP-1, -11) MAY take
  `workflow: "current"`. After the undo, the run's stored workflow text MUST become the
  workflow file as it is now, as LANE-RETRY-2a does for retry; the run's later resumes,
  other lanes included, use it. A file that equals the stored text reopens as stored (an
  earlier album of the same run may have switched it). Otherwise it is allowed per run only
  when all of these hold, else that run's albums are skipped naming the first that fails
  (`409` for the single-album route):
  - the current file is trusted (by content hash, SECURITY-10) and valid (WORKFLOW-5);
  - `to_step` (with `start_over`, each album's first per-album step) still exists after
    calls are expanded, with the same `uses`;
  - every other lane of the run that is not done sits at a step that also still exists
    with the same `uses`.
  A `run.lane.reopened` event records the album, the step, `workflow: current` and both
  content hashes. When the file
  changed since the run started, the reopen dialogs MUST offer "with the current workflow"
  and make it the default when allowed, else say why not (B-171's lesson).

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
undone; reopening past it MUST say so in the confirm dialog ("not undone: <step>"),
through `changes_outside_journal` (UNDO-STEP-16), which plugin step types set too.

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
   *Built as proposed:* undo keeps names and rules; the dialog says to remove them in
   Settings (text, no link yet).

## Tasks
UNDO-STEP-11 .. -15:
- [x] `POST /api/reopen` bulk route (per-album checks, skipped list) and
      `POST /api/reopen/check`; API and worker tests
- [x] Group card menu (-12); run page tick boxes and bar (-13); Pipeline step action (-14)
- [x] Header button always shown (-15); Vitest per behavior; Playwright: send a whole step
      back from the Pipeline page
- [x] `changes_outside_journal` step attribute and the dialogs' warning (-16)

Done (UNDO-STEP-1 .. -10):
- [x] Reopen: journal entries per album and step; undo; lane reset; requeue finished runs
- [x] Route, conflicts and `force`; tests per behavior
- [x] Decisions log table, writes at every decision route, `GET /api/decisions`, undo route
- [x] UI: "Undo from here…" and "Start this album over" on run page rows and review cards
- [x] UI: header undo button and menu
- [x] Regenerate schemas and the TS client; Playwright (UNDO-STEP-9)

Proposed with this spec, tracked here (2026-12-04):
- [x] F-CHOICE-GROUPS CHOICE-GROUPS-14: flag albums whose suggestion differs from the
      group's; Vitest
- [x] C-ALBUM-FACTS ALBUM-FACTS-7a: Known artist names in Settings (list, add, remove);
      beets contract test (comments kept); API and Vitest tests
- [x] UNDO-STEP-17: reopen and bulk reopen with `workflow: current`; targets and bulk check
      say whether the file changed and why a step can't switch; dialogs offer it ticked by
      default; API, worker and Vitest tests
