# F-LANE-RETRY: Retry a failed album from the step it failed at, and show where it is
Status: Implemented
Milestone: M5

## Context
B-087 (author, 2026-11-25): a failed album disappeared from the Pipeline tab. UI-REFRESH-27 now
keeps it visible ("Failed here"), and the default `run.failed` notification rule
(NOTIFY-7, -8) reports it. Two parts of B-087 are still open (F-UI-REFRESH open question 4c,
4d):

- The row doesn't say where the album's files are now. A failure after `move-to-staging`
  leaves the files in staging, not the inbox, so "Import again" on the Inbox tab has nothing
  to import.
- There's no way to carry on. Today the only fix is a new run on the staging folder, which
  imports the album a second time.

Before running on real music (author, 2026-11-29), a failed album should be recoverable
from the UI: fix the cause (a script, the beets config, a full disk), then retry the album
from the step that failed. This is unattended first (CLAUDE.md non-negotiable 6): a retry is
a person's choice, never automatic.

The retry reopens the lane in its own run, using C-LANES's resume machinery (LANES-8). It
doesn't start a new run, so the run's journal, outputs and undo (JOURNAL, `undo_run`) stay
in one place.

## Behavior
Retry:
- LANE-RETRY-1: `POST /api/runs/{run_id}/lanes/{album}/retry` MUST reopen a `failed` lane of
  a run that is `failed` or `succeeded`. The lane becomes `active` at the step it failed
  at (its step with status `failed`). Its failed step record for that pass is kept. The
  run becomes `queued`, and the server queues a resume job (LANES-8) whose passes start at
  that step. A run in another state is `409`, a lane in any state but `failed` is `409`,
  and an unknown lane is `404`. Other lanes are untouched: a `done` lane stays done and runs
  no step again.
- LANE-RETRY-2: A retry MUST run the workflow text stored with the run's job, as every resume
  does (C-LANES, SECURITY-10). It MUST use the run's vars and the outputs of the steps
  that already ran. The workflow's trust is checked again when the job starts. A workflow
  that is no longer trusted for that text fails the retry with the trust error, and the lane
  stays `failed`. Scripts and rules files the steps name are read from disk when the step
  runs, as always, so a fix to them is picked up.
- LANE-RETRY-2a: With `{workflow: "current"}` the retry MUST instead run the workflow file as
  it is now (author, 2026-11-29). From then on it is the run's stored text, so the run's later
  resumes use it too. The run's earlier steps and their outputs are kept as they ran. It is
  allowed only when all of these hold, else `409` naming the first that fails:
  - the file's text differs from the stored text;
  - the current file is trusted (by content hash, SECURITY-10), and is valid (WORKFLOW-5);
  - the failed step's id still exists, after calls are expanded, with the same `uses`.
  The lane resumes at that step's place in the new text. The `run.lane.retried` event
  (-4) records `workflow: current` and both content hashes.
- LANE-RETRY-3: A retried lane MUST then follow the normal rules. It can wait on review
  (LANES-5), fail again (the step gets a new pass record with the new error), or finish.
  The run's final state is computed again from all its lanes (LANES-9). A run whose only
  failed lane now finishes ends `succeeded`. `run.finished` is sent again with the new
  state and a `retried: [album]` field, and NOTIFY rules see it as any `run.finished`.
- LANE-RETRY-4: The run's events MUST record the retry: a `run.lane.retried` event with the
  album, the step, `workflow` (`stored` or `current`), who asked (`decided_by`, as for review decisions) and the old error.
  The run page shows it in the run log.
- LANE-RETRY-5: A lane that failed in a `run_level` step's pass (for example `beets.import`)
  MUST NOT be retried by album. `409` names the step and says to import the input again.
  Such a lane has no album in the library yet, or the step can't run for one album. Its row
  offers "Import again" for the run's input instead, the same action as the Inbox tab's
  (UI-REFRESH-26, DASHBOARD-1), when the workflow has a watch trigger and the input folder
  still exists (author, 2026-11-29).
- LANE-RETRY-5a (added 2026-12-04): A `run_level` step type MAY declare
  `retry_by_album = True` when a pass holding only the retried lanes does what it would have
  done for them: it works on the run's input or on lanes that already have albums, and
  brings no albums in. For such a step -5 doesn't apply. Its failed lanes are retried like
  any other (-1, -6, -8, with `stored` or `current` workflow text), and the resumed pass of
  that step runs with the retried lanes. `files.cleanup` MUST declare it (its pass cleans
  `path`, usually `{{ run.input }}`, the same for any lanes). `beets.import` and the other
  run-level steps don't. Why: lanes that failed in `files.cleanup` after their album was
  imported and moved had no way to go on: no per-album retry, and no "Import again" because
  the input folder was gone (author, 2026-12-04: 50 albums stopped at `empty-incoming`).

- LANE-RETRY-8: `POST /api/pipeline/retry {profile, workflow, step_id, workflow_text?: "stored"|"current"}` MUST retry every
  retryable failed lane the "Failed here" table lists for that step (UI-REFRESH-27), as -1
  does for each, one resume job per run. It answers `202` with the job ids and the albums it
  skipped (not retryable, or the run is no longer `failed`/`succeeded`), and never fails as a
  whole because one lane can't be retried (author, 2026-11-29).

UI:
- LANE-RETRY-6: Each "Failed here" row (UI-REFRESH-27) and each `failed` row of the run's
  lane table (LANES-15) MUST have a "Retry from <step>" button. It asks first, showing the
  step and its error ("Fix the cause first: the step runs again with the workflow as it was
  when the run started"). When the workflow file has changed since the run started, the
  dialog also offers "Retry with the current workflow" (-2a). It is greyed out with the
  reason when -2a's conditions don't hold (not trusted, step removed or changed type).
  Then it calls -1 and shows the album at that step ("At this
  step"). The button is absent when -5 applies. A stage with two or more retryable failures also has
  "Retry all N from <step>" above its "Failed here" table (-8), with one confirmation that
  lists the albums.

Where it is:
- LANE-RETRY-7: Each "Failed here" row MUST show the album's current folder, as the library
  reports it now: one read-only lookup per shown row through the read-only worker
  (WORKER-11, `GET /api/library` by album id). It also links to the album in the library
  grid (F-TAG-GRID). An album no longer in the library shows "not in the library". A
  `pending:` lane (not imported yet) shows its input folder from the run's input. When the
  read-only worker is unavailable the row shows "unknown", and the page still loads.

## Interfaces
```
POST /api/runs/{run_id}/lanes/{album}/retry      {note?: str, workflow?: "stored"|"current"}  -> 202 {job_id}
GET  /api/runs/{run_id}/retry-check?album=        -> {current: {changed: bool, allowed: bool, reason?: str}}
  404 unknown run or lane; 409 run not failed/succeeded, lane not failed, run_level step (-5)
POST /api/pipeline/retry {profile, workflow, step_id}             -> 202 {jobs: [id], skipped: [{album, reason}]}
event run.lane.retried {album, step_id, error, workflow, old_hash?, new_hash?, decided_by, note?}
event run.finished     {..., retried?: [album]}
PipelineOut.failed[]   gains: retryable: bool, step_id
```
UI: `pages/ReviewPage.tsx` ("Failed here" table) and the run page's lane table.

## Examples
foobar-style `write-tags` fails for "GBH - Punk Junkies" because the staging disk is full. The
run ends `failed`, the `run.failed` notification goes out, and the Pipeline tab's
`write-tags` stage shows 1 failed. The row says the album is in
`~/riffer-test/staging/GBH/Punk Junkies (2006)`. The author frees space and clicks
"Retry from write-tags". The run is queued. `write-tags` runs for that album only, then the
lane goes on to `final-write` and waits there. The other albums of the run are untouched.

## Extensibility
Nothing a plugin overrides. A step type that can't run for one album again declares it the
way it already does (`run_level = True`), and -5 refuses the retry. A run-level step type
whose pass is safe to repeat for some lanes declares `retry_by_album = True` (-5a).

## Security & safety
- Mutating route: Host, Origin and JSON-only checks as every route (F-SECURITY).
- No trust bypass: the stored text must still be trusted (-2). The current file is used only
  when asked for and when it is trusted by its own content hash (-2a).
- A retry never deletes or moves files by itself. It only runs the workflow's own steps,
  whose changes are ChangeSets journaled as usual.

## Non-goals
- Retrying from a different step than the failed one (LANES-17 covers going back for
  waiting lanes).
- Automatic retries or retry limits.
- Retrying a whole run (every failed lane across all steps at once).
- Mapping a renamed or moved step to its old one: the step id must stay the same (-2a).

## Open questions
1. ~~Stored workflow text or the current file?~~ Stored by default, with an opt-in "Retry
   with the current workflow" when it changed, is trusted and still has the failed step
   (author, 2026-11-29: "middle way"), -2, -2a.
2. ~~A finished run becoming `queued` again, or a linked follow-up run?~~ The same run goes
   back to `queued` (author, 2026-11-29), -1.
3. ~~"Retry all failed at this step" in the first cut?~~ Yes (author, 2026-11-29), -8.
4. ~~Refuse a run-level failure, or offer "Import again"?~~ Offer "Import again" from the
   input folder (author, 2026-11-29), -5.

### As implemented (2026-11-29)
- **Engine and worker:** a retry saves the lane as `waiting` with no holds at its failed step
  (`engine.lanes.failed_step`: the lane's last step with status `failed`), then sets the run's
  job back to `queued` (`AppDB.reopen`, which also clears `error` and `finished_at`). The
  existing resume (LANES-8) makes the lane active there. `worker.gates.retry_lanes` does
  both, and puts them back as they were when the run is no longer `failed`/`succeeded`.
  `run.finished` carries `retried` from the job payload on every later finish of that run.
- **Trust (-2):** decided again when the retry is asked, from the hashes, as for a new run
  (the server decides trust, SECURITY-10), and stored with the job. A stored text that
  needs trust and no longer has it fails at its step, as any run does.
- **Routes:** `POST /api/runs/{id}/lanes/{album}/retry` answers `202 {run_id, steps}` (the
  run's own job is queued again; there is no new job id). `POST /api/pipeline/retry`
  answers `202 {runs, albums, skipped: [{run_id, album, label, reason}]}`.
  `GET /api/runs/{id}/retry-check?album=` answers `{retryable, reason, step, error,
  current: {changed, allowed, reason}}`. `PipelineFailed` keeps `step` (no `step_id`) and
  gains `retryable`, `reason` and `import_input`.
- **Errors:** the row's and the event's error is the album's own target failure from the
  step's `run.step.finished` (`failed_targets`), else the step's `error`.
- **-5:** "Import again" shows when the run's input folder still exists; whether the
  workflow has a watch trigger isn't checked (the button starts a manual run on that
  input, as the Inbox tab's does).
- **-7:** the location comes from `GET /api/profiles/{p}/library?album=` (read-only
  worker). "In the library" opens the grid at `?query=id:<album>`; the grid now takes its
  first query from `?query=`. A run-level failure shows its input folder instead.
- **Tests:** `backend/tests/worker/test_lane_retry.py`, `tests/api/test_lane_retry_api.py`;
  `frontend/src/pages/ReviewPage.test.tsx`; Playwright `e2e/retry.spec.ts` with
  `e2e/retry-flow.yaml`.

## Tasks
- [x] engine: reopen a failed lane, resume from its failed step, recompute the run state (-1, -3)
- [x] worker/API: retry route, trust check, `run.lane.retried`, `run.finished` again (-1, -2, -4, -5)
- [x] pipeline API: `retryable`, `step_id`; location lookup (-7)
- [x] retry-all route (-8)
- [x] retry with the current workflow: check route, conditions, stored-text swap (-2a)
- [x] UI: Retry and Retry all buttons with confirmation, Import again for run-level failures, location column (-5 to -8)
- [x] tests for each behavior ID; Playwright: retry a failed album from the Pipeline tab
- [x] B-087 → Done
- [x] `retry_by_album` for run-level steps; `files.cleanup` declares it (LANE-RETRY-5a)
