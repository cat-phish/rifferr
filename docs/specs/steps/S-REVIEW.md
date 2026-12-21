# S-REVIEW: `review` gate step
Status: Implemented
Milestone: M1

## Context
`review` is the explicit human checkpoint in a workflow (architecture §3, step
table): the run stops at the gate until someone looks at the albums and decides
to continue or reject, e.g. before a `beets.command move` puts files in their
final place. Unattended use comes first (AGENTS.md non-negotiable 6): the gate
never needs someone watching while it waits. The decision arrives through the
review queue, possibly days later, and in M2 a notification announces it.

Pending ChangeSets are already gated by `apply: review` (C-CHANGESET
CHANGESET-7); this step doesn't collect or apply ChangeSets. It shows what the
run has done so far and asks for a decision. M1 has no lanes, so a gate pauses
the whole run; with lanes (M2) it pauses each matching album's lane, and the
decision becomes per album.

Author decisions (2026-11-11): the gate is an approval checkpoint (Continue /
Reject), not a batching point for ChangeSets. Reject stops the run by default;
`on_reject: undo` also undoes the run's applied ChangeSets.

## Behavior
- REVIEW-1: The step MUST accept `message` (a beets template evaluated per album, after `{{ }}` interpolation at step start), `show` (fields to display per album, default none), `on_reject` (`stop` | `undo`, default `stop`), and optional `timeout` (a duration such as `3d` or `12h`) with `on_timeout` (`continue` | `reject`, default `reject`). `on_timeout` without `timeout` MUST be a validation error.
- REVIEW-2: The gate MUST act on the step's album selection narrowed by `when` (RUN-2). If no album matches, the step MUST finish at once with "nothing to review" and not pause the run.
- REVIEW-3: Otherwise the step MUST create a review gate in the app DB, in state `pending`, holding for each matching album: its label, the evaluated `message`, the `show` field values, the run's changes to it so far (REVIEW-4), and whether this run imported it (the run marker, `rifferr_run`). It MUST emit `review.requested` with the gate id and album count, and finish, leaving the run suspended in `waiting_review` (RUN-14). Since C-LANES, only the gate's albums' lanes wait; the run is `waiting_review` once no lane is active (LANES-5, -7).
- REVIEW-4: "Changes so far" MUST be folded from the run's journal (C-JOURNAL): per album, item and field, the first `before` and the last `after` of applied entries that aren't undone, omitting fields that ended where they started. The run's `conflicted` ChangeSets for the album MUST be listed too. (Amended by the author, 2026-11-25.) Each change MUST name the steps whose ChangeSets made it, in run order ("manual" for an edit by hand), and each item MUST be named by its track label ("3. Title", "2-3. Title" on several discs), never its id. The list MUST group changes with the same field, before, after and steps into one row naming where they apply ("album field", "all 15 tracks (album field)", "tracks 1–4, 7", or one track; wording amended by F-REVIEW-POLISH REVIEW-POLISH-11), with every track in a tooltip; rows are lined and striped. Every change shows as old → new side by side, the old value struck through, never as an inline character diff (author, 2026-11-25). Changes to beets' date fields (`year`/`month`/`day`, `original_*`) on the album fold into one `date` / `original date` row (YYYY-MM-DD, the unchanged parts from the album's fields), naming the fields in a tooltip. The cover (`art_sha256`) shows as `cover` with before → after thumbnails from the art store, never the sha256. An `edit: true` gate shows the same list under its album check.
- REVIEW-5: A template error in `message` MUST fail that album's target (RUN-5 `on_error`). Under `continue`, the gate is created for the other albums.
- REVIEW-6: The gate's content MUST be fixed when it is created, so the decision refers to what the reviewer saw. A gate MUST be decided exactly once: `continue` or `reject`, with an optional note and the deciding user or `timeout`. A second decision MUST fail with `409 already_resolved`. Deciding emits `review.resolved`.
- REVIEW-7: On `continue`, the run MUST resume at the next step (RUN-14); since C-LANES, the gate's albums' lanes resume (LANES-8). The step record shows the decision, note, who decided and when.
- REVIEW-8: On `reject` with `on_reject: stop`, the run MUST end `cancelled` with reason `rejected_at_review`, later steps don't run, and the run's `proposed` ChangeSets become `rejected`. With `on_reject: undo`, the worker MUST first undo the run's applied ChangeSets newest first (JOURNAL-6) and log what was undone and any conflict that stopped it; the run then ends `cancelled` with reason `rejected_at_review` either way. Imports are not undone (C-JOURNAL non-goal), and the log says so when the run imported albums. Since C-LANES, a rejection ends and undoes only the gate's albums' lanes; the run ends `cancelled` with reason `rejected_at_review` only when every lane was rejected (LANES-11).
- REVIEW-9: With `timeout`, the server MUST store the gate's deadline and, once it passes, decide the gate with `on_timeout` (decided by `timeout`), including after a server restart: an overdue gate is decided at start-up.
- REVIEW-10: Cancelling a run waiting at a gate MUST set the gate to `cancelled`, and it can no longer be decided.
- REVIEW-11: A pending gate MUST survive server and worker restarts. The run stays `waiting_review` and resumes normally when the gate is decided.
- REVIEW-12: The step MUST NOT write to the library: it requires only `query` and `templates` capabilities, and a `continue` decision needs no worker job (the server queues the resumed run). Only `on_reject: undo` and a `continue` with held edits (REVIEW-15) run a worker job.
- REVIEW-13: (Approved by the author, 2026-11-25: a "final write" stage before the final move, edits held until approved.) With `edit: true` the gate MUST show each album as the final review's album check (S-LIBRARY-MOVE LIBRARY-MOVE-18): its cover with its size and "Change cover", the `show` fields and every field this run changed (an "All fields" switch lists all album and track fields), each changed value marked with its value before the run (the run's journal and the files' tags before the import, `GET /api/runs/{run_id}/albums/{album_id}/before`).
- REVIEW-14: At an `edit: true` gate every value MUST be editable with the tag grid's editor (TAG-GRID-5), marked as editable by a small pencil next to it, and a new cover MAY be picked (COVER-PICKER-22). Edits MUST NOT be written while the gate is pending: they are *held* on the gate (`PUT /api/reviews/{gate_id}/edits`, the whole list each time, each with the value the user saw as `old`), shown as old → new, and survive reloads and restarts. Only the gate's undecided albums may be edited; a gate without `edit: true` refuses edits (`400`). The editor MUST show the field's value before this run when it differs, with "Use this value" filling it into the editor without committing it (author, 2026-11-25).
  Amended 2026-12-21 by F-FIELD-SUGGEST. The gate uses the same profile and scope
  suggestions as the Library grid. Choosing a suggestion only fills the editor.
  Finishing the edit holds it on the gate.
- REVIEW-15: `continue` on an album with held edits MUST queue a worker job that applies them as one ChangeSet per album (source `manual` / `review`, the gate's run), journaled before anything changes, and only then decide the album and let its lane go on. If an edit conflicts (its `old` no longer matches, CHANGESET-8) or is refused (CHANGESET-11), nothing of that album is written, the album stays undecided with its edits held, and the job fails naming the fields. `reject` MUST discard the album's held edits unwritten (then REVIEW-8). Dropping only the edits MUST be a separate action ("Discard edits": the held list emptied, nothing decided), and the buttons MUST say which is which: "Write edits and continue" when edits are held, "Reject album" for reject, whose explanation names Discard edits.

### C-RUN amendment this spec needs
- RUN-14 (new; generalizes CHANGESET-7): A run MAY be suspended on *holds*: pending ChangeSets of an `apply: review` step (CHANGESET-7) and pending review gates (REVIEW-3). The states become `queued → running → (waiting_review → queued)* → (succeeded | failed | cancelled)`, plus `waiting_review → cancelled`. While suspended the run holds no worker. When its last hold is resolved and none ended the run, the server MUST queue it to resume at the step after the one that suspended it; earlier steps' outputs are restored from their step records. `run.waiting_review` carries the holds (ChangeSet ids and gate ids).

## Interfaces
```python
class ReviewParams(BaseModel):
    message: str | None = None          # beets template, per album
    show: list[str] = []
    on_reject: Literal["stop", "undo"] = "stop"
    timeout: Duration | None = None     # "30m", "12h", "3d"
    on_timeout: Literal["continue", "reject"] | None = None   # default reject when timeout set

GateState = Literal["pending", "continued", "rejected", "cancelled"]

class GateAlbum(BaseModel, frozen=True):
    target: TargetRef; label: str; message: str | None
    shown: dict[str, FieldValue]
    changes: list[FieldEffect]          # folded, REVIEW-4
    conflicted: list[str]               # ChangeSet ids
    imported_by_run: bool

class ReviewGate(BaseModel, frozen=True):
    id: str; profile: str; run_id: str; step_id: str
    state: GateState; albums: list[GateAlbum]
    created_at: datetime; deadline: datetime | None
    decided_at: datetime | None; decided_by: str | None   # "ui", "cli", "timeout"
    note: str | None
```
- App DB: `review_gates` (id, profile, run_id, step_id, state, body JSON, created_at, deadline, decided_at, decided_by, note).
- Events: `review.requested {gate_id, albums}`, `review.resolved {gate_id, decision, decided_by}`.
- The decision API (`POST /api/reviews/{id}/decision {decision, note?}`) and the review-queue screen belong to F-REVIEW-QUEUE.

Implementation notes (2026-11-12, added while implementing; not new behavior):
- `ReviewGate` also stores `on_reject` and `on_timeout`, so the server can act on a decision without reloading the workflow.
- Step API: `ctx.open_gate(requests: list[GateRequest], options: GateOptions) -> gate_id` (RUN-14 holds for any step type). `GateRequest` is `{album_id, message, shown}`; the engine adds label, changes, conflicted ChangeSets and the run marker check. Stores implement `engine.review.GateStore` (app DB: `AppReviewGates`).
- Server side: `WorkerSupervisor.decide_gate(gate_id, decision, by=, note=)` raises `GateResolvedError` (→ `409 already_resolved` in F-REVIEW-QUEUE), `KeyError` for an unknown gate, and `ValueError` when the run is gone or finished; while the run is queued or running the decision is queued as a worker job (REVIEW-POLISH-9). `decide_overdue_gates()` runs at start-up and from a timer that sleeps until the next deadline (at most 60 s).
- `on_reject: undo` runs as worker job kind `review_reject`. Holds are released by `AppDB.requeue_if_released`, one transaction over ChangeSet holds and gates.
- The `review` step's outputs: `gate`, `albums`; with `edit: true` there is one gate per album (F-REVIEW-POLISH REVIEW-POLISH-9) and `gate` holds their ids separated by spaces; after the decision also `decision`, `decided_by`, `decided_at`, `note` (folded from `review.resolved`, REVIEW-7). Durations: `core.duration.Duration` (`30m`, `12h`, `3d`, `1d12h`).

## Examples
```yaml
- id: check-compilations
  uses: review
  when: 'comp:1'
  with:
    message: 'Check $albumartist - $album before the files move'
    show: [albumartist, album, year, albumtype]
    on_reject: undo
- id: move
  uses: beets.command
  with: { command: move }
```
A run imports two albums, one a compilation, and a `tags.script` step changed its
`album` → the gate lists one album with its message, the four fields and
`album: "Hits" → "Hits (Compilation)"`; run → `waiting_review`. Reject → the
tag change is undone, the run ends `cancelled` (`rejected_at_review`), `move`
never runs, and the log notes the import itself stays. If neither album is a
compilation, the step logs "nothing to review" and `move` runs straight away.

## Extensibility
Other step types can raise holds the same way (RUN-14): e.g. M2 import decisions
and cover picks. The gate's content model is fixed.

## Security & safety
- The gate never writes tags; undo goes through the journal like any undo (C-JOURNAL).
- Decisions are mutating API calls behind the F-SECURITY middleware (F-REVIEW-QUEUE).
- `message` values are templates over the user's own tags, shown as text, never HTML.
- `message` is a template field under WORKFLOW-14: run values come out literal.

## Non-goals
- Per-album decisions and lanes (M2).
- Notifications (S-NOTIFY, M2); this spec only emits `review.requested`.
- Editing tags at the gate. Edits are manual ChangeSets (F-TAG-GRID).
- Undoing imports on reject (C-JOURNAL non-goal).

## Open questions
- None yet.

## Tasks
- [x] `edit: true` gates: album check, held edits, written on continue (REVIEW-13 .. -15).
- [x] Changes so far grouped, with steps and track labels (REVIEW-4 amendment).
- [x] `ReviewParams` + validation (timeout / on_timeout)
- [x] RUN-14 holds: `waiting_review`, resume after the suspending step, outputs restored
- [x] gate creation: selection, message, shown fields, journal fold, conflicted ChangeSets
- [x] app DB `review_gates` + decide once + events
- [x] reject: stop / undo; cancel while waiting
- [x] deadlines and timeout decisions, including at start-up
