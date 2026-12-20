# F-BATCH-STEPS: Batch steps across runs
Status: Implemented
Milestone: M5

## Context
Decision record: [ADR-001](../../adr/001-cross-run-batch-steps.md). Builds on C-LANES
(lanes, holds, passes), C-RUN (run states), F-WORKER WORKER-16 (job order),
S-BEETS-COMMAND and S-SHELL. Architecture §2, §2a.

Each album folder that lands in `incoming` starts its own run, and one worker per profile
runs one job at a time (F-WORKER). After a person decides a review, the album's run resumes
and runs every following step at once. In `examples/workflows/main.yaml`, that includes
`replaygain` (`beets.command replaygain -a`), which takes tens of seconds per album. While it
runs, the next decision and new imports wait.

beets' ReplayGain plugin already uses several threads (`replaygain.threads`, default
`os.cpu_count()`), but it splits work per album. A call for one album uses one core. Our runs
almost always hold one album, so the threads are never used.

This spec adds two things:

1. A step option `batch:`. Albums that reach a batch step wait there ("parked"). Later the
   step runs once for the parked albums of **all runs** at that step, in chunks, so one
   `beet replaygain -a` call covers several albums and uses several cores. Then each album
   goes on in its own run.
2. ~~A job order inside the `run` tier by earliest next step~~. Removed 2026-12-18 (author):
   with a large backlog, every new import went ahead of every imported album, so nothing
   reached the library until all albums were imported. Runs are claimed oldest first again
   (WORKER-16); see -17.

Until now a step pass only covered lanes of one run (LANES-3). A batch pass spans runs, but
each album's step record, outputs and change log still belong to its own run.

Terms: a **batch step** is a step with `batch:`. A **parked lane** is a lane waiting at a
batch step with hold kind `batch` (docs/glossary.md). A **batch** is one execution of a batch
step for the albums parked there; it runs in **chunks** of at most `chunk` albums.

## Behavior
### Declaring a batch step
- BATCH-STEPS-1: A step MAY set `batch:` next to `when:` and `apply:` (engine level, not
  inside `with:`). Its keys: `idle_after` (a duration as in S-REVIEW, default `5m`) and
  `chunk` (a positive integer, default: the worker's CPU count from
  `os.process_cpu_count()`, falling back to `os.cpu_count()`, then `1`). `batch: {}` uses
  both defaults. An unknown key, `idle_after` below `0s`, or `chunk` below 1 MUST be a
  validation error.
- BATCH-STEPS-2: A step type MAY declare `batchable = True`, a class attribute or a function
  of the step's raw `with:` mapping, as `run_level` is (LANES-6 notes). `rifferr validate`
  MUST reject `batch:` on a step whose type isn't batchable for that `with:`, naming the step
  and type. Built-ins that declare it: `beets.command`, and `shell` with `per: album` and
  `emits: none`. A `run_level` step is never batchable.

### Parking
- BATCH-STEPS-3: When a pass of a run reaches a batch step, the engine MUST NOT run the step.
  Every lane of that pass that the step's `when:` matches becomes `waiting` with hold kind
  `batch` and ref `<workflow>:<step_id>` (`lane.waiting`, LANES-2). Lanes that `when:` doesn't
  match skip the step as usual and go on in the same pass.
- BATCH-STEPS-4: A run whose lanes are not active and whose waiting lanes are **all** parked
  MUST enter the new run state `waiting_batch` and emit `run.waiting_batch`. A run with any
  other hold (review, choice, cover, cleanup, …) is `waiting_review` (LANES-7), because a
  person is needed. Like `waiting_review`, `waiting_batch` holds no worker. Its transitions:
  to `queued` (a resume, LANES-8) and to `cancelled`. Amends RUN-1 and LANES-7.
- BATCH-STEPS-5: `run.waiting_batch` MUST NOT send a notification (S-NOTIFY). A parked lane
  MUST NOT appear in the review queue.

### Which albums run together
- BATCH-STEPS-6: Parked lanes MUST be grouped into one batch when they share the profile, the
  workflow name, the step id, and the step's **resolved parameters**: its `with:` after
  `{{ }}` interpolation for that run, plus its `when:`. Lanes with different resolved
  parameters (for example a run that used other `vars`) form separate batches. Why: one
  `beet` call must mean the same command for every album in it.
- BATCH-STEPS-7: A chunk MUST hold at most `chunk` albums, taken in the order they were
  parked (oldest first). One chunk MAY hold albums from several runs.

### When a batch starts
- BATCH-STEPS-8: The server MUST start a batch on its own when all of these hold for the
  profile:
  - the profile has no queued jobs (any kind);
  - either the profile's review queue is empty, or no **change** was made on the profile for
    `idle_after`.

  A **change** is any mutating API request for that profile that succeeds: review decisions,
  choice and cover picks, import decisions, edits, undo, reopen, send-back and lane retries.
  GET requests don't count. The time of the last change is kept in server memory, not
  persisted. After a server start it counts from the start.
  Example: one album parked and an empty review queue: the batch starts at once.
- BATCH-STEPS-9: Starting a batch MUST queue a job of kind `batch` (`{profile, workflow,
  step_id, params_hash}`). It runs **one chunk** and ends. If albums are still parked at that
  step, the start rule (-8) is checked again, so jobs queued meanwhile (decisions, imports,
  resumes) run first. A person who comes back mid-batch waits at most one chunk.
- BATCH-STEPS-10: **Run now** (`POST /api/pipeline/batch`) MUST queue a `batch` job for that
  step whatever the timer and review queue say. It covers the albums parked when it was
  pressed: their later chunks start without the idle condition, but still after queued jobs
  (-9). Albums parked later wait for the normal rule. A `batch` job from Run now is claimed
  in the `run` tier, oldest first like a run job (WORKER-16).
  Run now MUST stay available while a chunk of that step is running: it then adds the
  albums parked at that moment to the ones whose chunks skip the idle condition, and queues
  no second job while one is running (-11) (author, 2026-12-15).
- BATCH-STEPS-11: Two batches of the same profile MUST NOT run at once (one worker, one job,
  F-WORKER). With several batch steps waiting, the one earliest in its workflow starts first.

### Running a chunk
- BATCH-STEPS-12: A chunk MUST run the step once with `ctx.selection` set to the chunk's
  albums. For `beets.command` that is one `beet` call whose query has the chunk's album ids
  (LANES notes, BEETS-COMMAND-4) and, instead of one run marker, every run marker of the
  chunk's runs as an OR group, so the command still never runs on the whole library. For
  `shell` with `per: album` the albums run one at a time, as SHELL-3 says. The step's
  `timeout` applies per call.
- BATCH-STEPS-13: If a `beets.command` chunk fails (non-zero exit, signal, timeout), the
  worker MUST run the step again for each album of that chunk on its own, in order. An album
  that fails again fails only its own lane, under the step's `on_error` (LANES-10). The
  others go on. A single-album chunk that fails is not run again. `shell` per album already
  fails per album (SHELL-8), so it isn't run again.
- BATCH-STEPS-14: After a chunk, for each run in it, the engine MUST record what it would have
  recorded for a pass of that step in that run:
  - one step pass for the run (LANES-4), with `lanes` = that run's albums in the chunk,
    status, timings, and a `batch` field `{id, chunk, albums, runs}` saying it ran shared;
  - `run.step.started` and `run.step.finished` on that run's stream, with `pass` and `lanes`;
  - outputs computed over that run's albums only: for `beets.command`, `albums`, `changed`
    and `restored` (BEETS-COMMAND-12, -18). `{{ steps.<id>.<key> }}` then resolves per run as
    LANES-4 says;
  - the per-album change log (BEETS-COMMAND-12) and restore ChangeSets (BEETS-COMMAND-17)
    for that run's albums, journaled in that run;
  - the command's own output lines (stdout, stderr) once on the stream of every run in the
    chunk, each line marked with the batch id, because beets output can't be split by album.
- BATCH-STEPS-15: After the chunk, each lane in it MUST have its batch hold resolved
  (`Engine.resolve_hold`, LANES-8), so its run gets a resume job at the step after the batch
  step. A lane that failed ends as -13 says.

### Leaving a batch
- BATCH-STEPS-16: A parked lane MUST leave its batch when:
  - its run is cancelled: the lane ends `cancelled` (LANES-13);
  - its album is no longer in the library when the chunk starts: the lane ends `gone`
    (LANES-12) and the chunk runs without it;
  - it is sent back to an earlier review step (LANES-17): its batch hold is cleared like a
    ChangeSet hold. Amends LANES-17, which allowed send-back only for lanes waiting on
    ChangeSets.

  Parked lanes persist in the lane store, so a restart keeps them. A chunk interrupted by a
  server shutdown (WORKER-8, -14) leaves its lanes parked; they run in a later chunk.

### Job order
- BATCH-STEPS-17: Within the `run` tier of WORKER-16, the worker MUST claim run and `batch`
  jobs oldest first, whatever their next step: a resumed run keeps its place ahead of newer
  runs. (Amended 2026-12-18, author: this was "lowest next-step index first", so that albums
  reach a batch step together. That made every new import wait-free and every imported album
  wait for the whole backlog. Batches gain nothing from it, because a batch starts only when
  the profile has no queued jobs, -8.) The `jobs.next_step_index` column (migration 030)
  stays in the database, unused.

### Visibility
- BATCH-STEPS-18: `GET /api/pipeline` MUST list, per batch step with parked albums: the step,
  the number of parked albums and runs, `idle_after`, whether a chunk is running (and which:
  "chunk 2 of 3"), and why it hasn't started (`jobs_queued`, `review_active` with the time it
  starts if nothing changes, or `none`).
- BATCH-STEPS-19: The Pipeline tab MUST show each such step's stage with "Waiting for batch:
  <step>, <N> albums, runs after <idle_after> with no changes" (or "runs when the queue is
  empty", or "running chunk 2 of 3"), and a **Run now** button. The Review page MUST show a
  one-line banner with the same count and **Run now** while any album is parked. Both update
  over SSE (`batch.*` events on `/api/events`), never by polling.

### Reference workflow
- BATCH-STEPS-20: In `examples/workflows/main.yaml`, `replaygain` MUST sit immediately before
  `final-write` (followed directly by `final-move`, while the album is still in staging) and
  set `batch: {}` (amended 2026-12-19, author: placing `replaygain` between `final-write` and
  `final-move` caused send-backs from `final-move` to `final-write` to cross a non-undoable
  command and re-queue ReplayGain). `docs/coverage.md` MUST say so.

## Interfaces
```yaml
- id: replaygain
  uses: beets.command
  batch:
    idle_after: 5m   # default 5m
    chunk: 8         # default: CPU count
  with: { command: replaygain, args: ["-a"] }
```

```
StepSpec.batch: BatchSpec | None          # {idle_after: Duration = 5m, chunk: int | None}
StepType.batchable: bool | Callable[[dict], bool]   # default False
RunState: + waiting_batch                  # additive; schema and TS client regenerate
Hold kind: batch, ref "<workflow>:<step_id>"
Job kind: batch {profile, workflow, step_id, params_hash, run_now: bool}
Job: + step_order (run's step ids, for -11)
StepPass: + batch: {id, chunk, albums, runs} | None

POST /api/pipeline/batch {profile, workflow, step_id} -> 202 {job_id}
  404 no such step; 409 nothing parked there
PipelineOut: + batches[]: {workflow, step_id, albums, runs, idle_after, running,
                           chunk?: {n, of}, blocked_by: "jobs_queued"|"review_active"|"none",
                           starts_at?: datetime}

events (run stream): run.waiting_batch
events (/api/events): batch.started {profile, workflow, step_id, batch_id, chunks, albums},
                      batch.chunk.finished {..., chunk, failed: [album]},
                      batch.finished {..., albums}
```
UI: Pipeline tab stage row; Review page banner (`pages/ReviewPage.tsx`).

## Examples
Three albums are decided at `final-write` within a minute; two more wait in review. Each
lane reaches `replaygain` and parks; their runs become `waiting_batch`. The reviewer keeps
working, so the batch waits. Five minutes after the last decision, the worker is idle, and a
`batch` job runs one chunk with all three albums: one `beet replaygain -a` call, three cores.
Each run gets a `replaygain` pass with its one album, a change log line, and a resume job.
Each album then reaches `final-move` and waits for the move review.

A chunk of 8 fails because one album has a corrupt file. The worker runs `replaygain` for
each of the 8 alone. Seven succeed; the corrupt one fails its lane (`on_error: stop`) and
shows in "Failed here" with Retry (F-LANE-RETRY).

Job order: a decision resumes run A at `final-move` (index 30) while new run B (index 0)
is queued. The worker runs B first, so B's album reaches review sooner.

## Extensibility
A plugin step type opts in with `batchable`. By declaring it, the step type promises:
- its result for an album does not depend on which other albums share the chunk;
- running it again for an album after a failed chunk (-13) is safe.

The engine owns parking, grouping, chunking, starting and per-run records. A step type
never sees runs; it sees a selection, as today.

## Security & safety
- A batch runs only steps that already passed trust for each run's workflow text
  (SHELL-12, BEETS-COMMAND-13). Grouping by resolved parameters (-6) means a chunk never
  mixes workflow texts with different commands. A run whose workflow is no longer trusted
  fails its lane at the chunk with the trust error, and is left out of the chunk.
- The run-marker OR group (-12) keeps `beet` from running on albums outside the chunk.
- Run now is a mutating JSON endpoint under the same Host, Origin and auth rules as others.
- `beets.command` with a non-idempotent subcommand (for example `move`) can do work twice
  when a chunk fails (-13). The step docs MUST warn about this; `validate` doesn't detect it.

## Non-goals
- Running several lanes or workers at the same time (B-050 stays deferred; beets' single
  SQLite library makes concurrent writes risky, B-079).
- Batching tag scripts, covers, or other in-process step types.
- A hard maximum wait that interrupts an active user.
- Pausing a `beet` process in the middle of a chunk.
- A notification for parked albums.

## Open questions
1. Resolved (author, 2026-12-15): LANES-17 send-back of a parked lane is allowed
   and clears the batch hold (-16).
2. Resolved (author, 2026-12-15): a chunk that spans runs records one pass per run
   with per-run outputs, and the command's output lines go to every involved run's log (-14).
3. Resolved (author, 2026-12-15): default `chunk` uses
   `os.process_cpu_count()` (CPU affinity, so `--cpuset-cpus` counts), not the container's
   CPU quota (`--cpus`). beets' own `replaygain.threads` default is `os.cpu_count()`; a user
   with a CPU quota sets `chunk` and `replaygain.threads` by hand.
4. Resolved (author, 2026-12-15): `shell` with `emits: changes` is not batchable in
   this version (-2), so a batch never proposes ChangeSets that need review. Allow it later?
5. Resolved (author, 2026-12-15): Run now stays available while a chunk of the same step
   runs; it takes effect from the next chunk (-10).

## Tasks
- [x] Engine: `batch:` in `StepSpec` and the JSON schema; `batchable` on step types;
  validate errors (-1, -2).
- [x] Engine: park lanes with hold kind `batch`; run state `waiting_batch` and transitions;
  `run.waiting_batch`, no notification (-3 to -5).
- [x] Server: last-change time per profile; start rule; `batch` job kind; Run now endpoint
  (-8 to -11).
- [x] Worker: run one chunk across runs; failed-chunk rerun; per-run passes, outputs, logs,
  journal; resolve holds (-12 to -15).
- [x] Lanes leaving a batch: cancel, gone, send-back (-16).
- [x] Job order by next step index (-17). Reverted to oldest first 2026-12-18.
- [x] API + UI: pipeline batches, Pipeline stage, Review banner, `batch.*` events (-18, -19).
- [x] `main.yaml` replaygain move and `batch: {}`; `docs/coverage.md` (-20).
- [x] Regenerate schemas and the TS client; ADR-001 status to Accepted.
- [x] Playwright: park two albums from two runs, press Run now, both reach `final-move`.
