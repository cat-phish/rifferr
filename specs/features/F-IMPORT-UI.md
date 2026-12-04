# F-IMPORT-UI: Import decisions in the review queue
Status: Implemented
Milestone: M2

## Context
Architecture §2a ("Unattended policy") and §3 (`beets.import`): `mode: auto` applies
strong matches, and every ambiguous album becomes an **import decision** in the review
queue. Only that album's lane waits (C-LANES LANES-14). `mode: interactive` asks about
every album. Reference checklist line 2 ("Run `beet import` … and try to match albums or
skip") is the human half of this. S-BEETS-IMPORT implemented `mode: quiet` only and left
`auto` and `interactive` to this spec (BEETS-IMPORT-8).

beets asks import questions as terminal prompts inside one synchronous `ImportSession`
(architecture §8). An unattended import can't hold that session open for days while it
waits for an answer. So this spec splits each album's import into two beets sessions:

1. **Lookup** (during the step): the session gets beets' candidates for each album.
   It applies a strong match at once. For any other album it stores the candidates as a
   decision and skips the album, leaving its files where they are.
2. **Apply** (after the decision, in a worker job): a new session imports that one
   folder with the chosen action. To pick a candidate it looks the candidate up again by
   its id (beets' `search_ids`), so nothing from the first session has to be kept alive.

Prior art: beets-flask (MIT, architecture §1) also keeps preview and import separate. Its
previews hold candidates with ids, distances and track mappings, and manual searches add
candidates to a task by `search_ids`, artist or album. Its auto-import threshold falls back
to beets' `match.strong_rec_thresh`. Rifferr does the same, but through workflows, lanes
and the review queue.

This spec amends S-BEETS-IMPORT (BEETS-IMPORT-8), F-REVIEW-QUEUE (a third queue item kind)
and C-LANES (a `skipped` lane state, IMPORT-UI-17).

## Behavior

### Modes
- IMPORT-UI-1: `beets.import` MUST accept `mode: auto` and `mode: interactive` (amends BEETS-IMPORT-8).
  - In `auto`, an album with a strong recommendation (beets' own `match.strong_rec_thresh`, not a Rifferr setting) MUST be imported with its best candidate, as in quiet mode. Every other album MUST become an import decision.
  - In `interactive`, every album MUST become an import decision, strong matches included.
  - `quiet` is unchanged (BEETS-IMPORT-4).
  - The default mode MUST be `auto` (changes the published default from `quiet`; noted in the release notes).
  - `mode: auto` with `import.timid: yes` in the user's beets config MUST behave as `interactive`.
  - Loose tracks (singleton tasks) MUST keep quiet behavior in every mode: a strong match or `quiet_fallback`, never a decision.
- IMPORT-UI-2: In both modes the lookup MUST use the user's beets config and plugins (metadata sources, `match.*` weights, `max_candidates`). Rifferr MUST NOT reorder, filter or rescore beets' candidates.
- IMPORT-UI-3: A duplicate found while importing with `duplicate_action: ask` MUST become an import decision of kind `duplicate`, not a skip (quiet mode keeps skipping it, BEETS-IMPORT-4). Its choices are beets' own: `skip`, `keep` (both), `remove` (the old album) and `merge`.

### Lookup: creating a decision
- IMPORT-UI-4: For each album that needs a decision, the step MUST store an import decision in state `pending`. The decision holds:
  - the album folder path and its fingerprint (F-TRIGGERS `fingerprint`);
  - the folder's current items (path, format, length and their tags: artist, album, title, track, disc);
  - beets' candidates in beets' order. Each candidate has a stable id `<data_source>:<album id>`, its source, artist, album, year, country, label, catalog number, media, track count, distance (0–1) and beets' penalty names, plus a track mapping: per item the matched track, title changes, and the missing and unmatched tracks;
  - for kind `duplicate`, the existing albums it duplicates (snapshots);
  - the step's resolved `options` and `set` (after interpolation), so the later apply uses the same settings.
- IMPORT-UI-5: Every decision MUST get a pending lane `pending:<decision id>` (C-LANES LANES-14), labelled with the folder name and positioned at the step after `beets.import`, with an `import` hold whose ref is the decision id. The album's files MUST stay untouched until the decision is applied.
- IMPORT-UI-6: Creating a decision MUST emit `import.requested {decision_id, path, kind, candidates}` (the count) on the run's stream and on `/api/events`. The step's outputs MUST gain `decisions` (a count), and its log one line per decision ("waiting for an import decision").

### Deciding
- IMPORT-UI-7: `GET /api/review` MUST list pending import decisions as queue items of kind `import` (amends REVIEW-QUEUE-1). `GET /api/imports/{id}` MUST return the full decision.
- IMPORT-UI-8: `POST /api/imports/{id}/decision {action, candidate_id?, duplicate_action?, note?}` MUST accept these actions:
  - `candidate`: import with that candidate (its `candidate_id` must be listed);
  - `asis`: import with the current tags (beets' as-is);
  - `skip`: don't import;
  - for kind `duplicate`, one of IMPORT-UI-3's choices.

  A decision is made exactly once: a second decision answers `409 already_resolved`, like gates (REVIEW-6). The answer is `202 {job_id}`, and the result arrives as `job.finished` (REVIEW-QUEUE-10).
- IMPORT-UI-9: `POST /api/imports/{id}/lookup {ids?, artist?, album?}` MUST queue a worker job that looks the folder up again and adds the candidates found to the decision. It uses beets' `search_ids`, or `search_artist` and `search_album`. Candidates already listed aren't repeated, and the decision stays `pending`. With no fields it repeats the plain lookup and replaces the candidates. ids: at most 10, each at most 200 characters; free text: at most 200 characters.
- IMPORT-UI-10: With `with.decision_timeout` set (a duration), an undecided decision MUST be decided with `with.on_timeout` (`skip` or `asis`, default `skip`) once the deadline passes, decided by `timeout`, including at server start-up (as REVIEW-9). Without `decision_timeout` a decision waits indefinitely.

### Applying
- IMPORT-UI-11: The decision job MUST run in the profile's worker. If the folder's fingerprint no longer matches, it MUST NOT import. The decision stays `pending` with the error "the folder changed; look it up again". It is never looked up again automatically, so the user never applies a match they didn't see. Otherwise:
  - `candidate`: a beets import of that folder alone, with `search_ids` set to the candidate's album id, applying the candidate with that id. If the lookup no longer returns it, the decision stays `pending` with that error.
  - `asis`: a beets import of that folder alone, as-is.
  - `skip`: no import. Skip MUST succeed even when the fingerprint no longer matches or the folder is gone, since it touches nothing (B-072).
  - a `duplicate` choice: a beets import with that `duplicate_action`.

  Imports use the stored `options` and `set` and mark the album with the run (BEETS-IMPORT-5, -13).
- IMPORT-UI-12: After a successful apply the decision MUST become `applied` (or `skipped`) with `decided_by`, `decided_at`, `note` and the album id, and `import.resolved {decision_id, action, album_id?}` MUST be emitted. Then:
  - the lane `pending:<id>` MUST be renamed to the album id, keeping its position and history (LANES-14), or end `skipped` for `skip` (IMPORT-UI-17);
  - the hold MUST be resolved (`Engine.resolve_hold`);
  - the run MUST be requeued if released (LANES-8) or settled (LANES-7, -9).
- IMPORT-UI-13: If applying fails for any other reason (beets error, lookup error), the decision MUST stay `pending` with the error shown, and the run log gets an error line. Retrying with the same or another action is allowed.
- IMPORT-UI-14: Cancelling the run MUST cancel its pending decisions (state `cancelled`, as REVIEW-10); their lanes end `cancelled` (LANES-13).

- IMPORT-UI-17: Lanes MUST gain the final state `skipped` (amends C-LANES LANES-2): an album the user chose not to import. It is not a failure, and for the run's final state (LANES-9) it counts like `done`. A run whose lanes are all `skipped` ends `succeeded`.

### UI
- IMPORT-UI-15: The review queue MUST render an import decision with:
  - the folder path and its current items' tags;
  - the candidates, best first, each with distance as a percentage, source, year, label, catalog number and track count, plus a link to the release on its source when beets gives one;
  - for a selected candidate, a track table: current title → candidate title, length, and missing or unmatched tracks;
  - the buttons "Import this match", "Import as-is" and "Skip";
  - "Search by ID" and "Search by artist and album" fields (IMPORT-UI-9);
  - for kind `duplicate`, the existing albums and the four choices.

  An error from IMPORT-UI-11 or -13 MUST be shown on the item with "Look up again". Labels use beets' terms (candidate, as-is, distance, `search_ids`) and link the beets importer docs.
- IMPORT-UI-16: The run page lane table (LANES-15) MUST show a pending lane's hold as "import decision", linked to the queue item.
- IMPORT-UI-18: `ImportCandidate.url` MUST be null unless it is an http(s) URL; the UI re-checks.
- IMPORT-UI-19: When a run imports an album folder (by its `beets.import` step or by an applied decision), every other run's pending, unclaimed import decision in the same profile for that same folder MUST be resolved as `skipped`, with `decided_by: rifferr` and the note "superseded: run <id> imported this folder". `import.resolved` is emitted and the lane ends `skipped` (IMPORT-UI-17), as for a manual skip. A decision a job holds is left alone. Folders are compared as the backend reports them: beets reports an imported album's folder, which is the source folder only for in-place imports (`copy: no`, `move: no`). (B-071, 2026-11-20: a stale decision made FILES-CLEANUP-7 treat the folder as busy.)
- IMPORT-UI-20: An import decision MUST store the backend's `lookup_problem` (BEETS-IMPORT-19) when it is created and again after each lookup. While it is set and there are no candidates, the queue item MUST show it, as text, in place of "beets found no candidates" (B-069, 2026-11-20).
- IMPORT-UI-21: When an applied `candidate` or `asis` decision finds that the album duplicates one in the library, and the step's `duplicate_action` is `ask` or unset, the decision MUST stay pending and become kind `duplicate` (with the chosen candidate and the existing albums, IMPORT-UI-3) instead of failing. It MUST move to the bottom of the review queue, as a new question, so the click that answered it doesn't land on it again (author, 2026-12-03). An explicit `duplicate_action: skip` MUST fail with a reason naming the duplicate, never "nothing was imported" (2026-12-03: such albums kept failing silently).
- IMPORT-UI-22: The duplicate choice `remove` MUST ask for confirmation before it is sent. The confirmation MUST list the old albums with their paths and say that beets permanently deletes their files inside the library folder, which undo cannot restore (beets `remove_duplicates`). Cancelling sends nothing.

Implementation notes (2026-11-13, added while implementing; not new behavior):
- Questions come back in `ImportResult.questions`, not through the `decide` callback: the backend's import returns them, and the step calls `ctx.request_import` for each. `DecisionCallback` stays in the protocol, reserved. The old `backends.base.ImportDecision` (a per-folder outcome) is renamed `ImportOutcome`; `ImportDecision` is now the stored decision (`core.imports`).
- `lookup(path, *, ids, artist, album)` returns an `ImportQuestion` rather than a candidate list, so a lookup also refreshes the folder's fingerprint and items. After a plain lookup of a changed folder the decision can be applied again (IMPORT-UI-11: never automatically).
- The decision body is `{action, candidate_id?, note?}`; for kind `duplicate` the action itself is the duplicate choice (`skip`, `keep`, `remove`, `merge`), so there is no separate `duplicate_action` field. The duplicate's candidate is the match beets found before asking.
- A duplicate decision has no as-is answer: on timeout it is always skipped, whatever `on_timeout` says. Skipping changes nothing in the library.
- Decisions are claimed by one worker job at a time (app DB column `claim`). An answer or lookup while a job holds the decision answers `409 busy`; a failed job releases the claim and keeps the error (IMPORT-UI-13).
- Validation errors answer `400 bad_request`, as every other route (API errors), not `422`.
- beets 2.14 has no `match.max_candidates`; IMPORT-UI-2's contract test uses `match.strong_rec_thresh` and `match.ignored` instead.
- The contract tests use a fixture metadata-source plugin (`tests/backends/beets/beetsplug/rifferrfixture.py`, releases from a JSON file) instead of recorded MusicBrainz responses: no network, and the same plugin serves the Playwright test.
- Lane labels: a pending lane is labelled with the folder name; on import it is renamed to the album id and relabelled `albumartist - album`.
- Overdue decisions are checked by the same timer as review gates, which also runs at server start-up.

## Interfaces
```yaml
- id: import
  uses: beets.import
  with:
    path: "{{ run.input }}"
    mode: auto                  # quiet | auto (default) | interactive
    decision_timeout: 7d        # optional (IMPORT-UI-10)
    on_timeout: skip            # skip | asis
```
```python
ImportDecisionKind = Literal["match", "duplicate"]
ImportDecisionState = Literal["pending", "applied", "skipped", "cancelled"]

class ImportCandidate(BaseModel):
    id: str                     # "<data_source>:<album id>", e.g. "MusicBrainz:<mbid>"
    source: str
    artist: str; album: str
    year: int | None; country: str | None; label: str | None
    catalognum: str | None; media: str | None
    tracks: int
    distance: float             # 0 (perfect) .. 1
    penalties: list[str]        # beets' penalty names
    mapping: list[TrackMatchOut]      # item -> track, title change, length
    missing: list[str]; unmatched: list[str]
    url: str | None

class ImportDecision(BaseModel):
    id: str; profile: str; run_id: str; step_id: str
    kind: ImportDecisionKind
    path: str; fingerprint: str
    items: list[FolderItem]                 # path, format, length, current tags
    candidates: list[ImportCandidate]
    duplicates: list[AlbumSnapshot]         # kind duplicate
    options: dict[str, str | bool]; set_fields: dict[str, str]
    state: ImportDecisionState
    error: str | None
    deadline: datetime | None; on_timeout: Literal["skip", "asis"]
    decided_by: str | None; decided_at: datetime | None; note: str | None
    album_id: str | None
```
- Step API, public like `ctx.open_gate` (non-negotiable 7): `ctx.request_import(decision) -> id`. The engine stores the decision through an `ImportDecisionStore` and calls `ctx.hold("pending:<id>", "import", id)`.
- Step API: `ctx.imported_folder(path)` tells the engine a step imported that album folder (IMPORT-UI-19). `beets.import` calls it for each `imported` outcome.
- Backend: `LibraryBackend.import_folder(..., mode="auto" | "interactive", decide=...)`. The `decide` callback gets a structured question and returns "defer" (lookup). A new `import_decided(path, action, *, candidate_id=None, duplicate_action=None, run_id, options, set_fields)` does the apply. A `lookup(path, *, ids=(), artist=None, album=None) -> list[ImportCandidate]` serves IMPORT-UI-9. Capability `import_decisions`.
- beets in-process (architecture §8): an `ImportSession` subclass using `choose_match`, `resolve_duplicate`/`get_duplicate_action`, `task.candidates`, `task.rec`, and the `import.search_ids`, `search_artist` and `search_album` config. Contract tests pin them with recorded MusicBrainz responses.
- App DB: `import_decisions` (id, profile, run_id, step_id, kind, state, body JSON, created_at, deadline, decided_at, decided_by, note, error). Worker job kinds `import_decision`, `import_lookup`.
- API: `GET /api/imports/{id}`, `POST /api/imports/{id}/decision`, `POST /api/imports/{id}/lookup`. `QueueItem.kind` gains `import` with an `import_decision` field.
- Events: `import.requested`, `import.resolved` (run stream and `/api/events`).

## Examples
Inbox with three album folders. `mode: auto`, beets finds a strong match for X and Y and
two weak candidates for Z:

1. `import` imports X and Y. Z gets decision D1 with 2 candidates and lane `pending:D1` at `tags`.
2. X and Y run the rest of the workflow and end `done`. The run is `waiting_review`.
3. The user opens D1, searches by ID `MusicBrainz:<mbid>`, gets a third candidate (6 %
   distance) and picks it. The decision job imports Z with that release, renames the lane
   to `album-42`, and the run resumes at `tags` with Z alone.

Reference workflow (`foobar-style.yaml`): checklist lines 1–2 become one step:
```yaml
- id: import
  uses: beets.import
  with: { path: "{{ run.input }}", mode: auto }
```
Strong matches import unattended (line 1); the rest wait as import decisions (line 2).

## Extensibility
- Other backends implement `import_folder` with decisions, `import_decided` and `lookup` behind the `import_decisions` capability. The decision model is backend-neutral (the candidate source is a string).
- beets metadata-source plugins (Discogs, Spotify, …) add candidates without Rifferr changes, because candidates come from beets.
- Fixed: one decision per album folder, the actions listed in IMPORT-UI-8, and candidate ids made of `data_source` and album id.

## Security & safety
- The decision API never takes a path. The folder is fixed when the decision is created, and the apply job checks its fingerprint (IMPORT-UI-11).
- Search input is plain strings with length limits, passed to beets' lookup and never to a shell.
- Mutating routes follow the always-on rules: JSON only, Host/Origin checks, auth (F-SECURITY).
- Lookups contact metadata services only from the worker. Tests use recorded responses, with no network (testing rules).
- Imports are not undone by run undo (C-JOURNAL non-goal). The UI says so on the decision.

## Non-goals
- Per-track (singleton) decisions: loose tracks keep quiet behavior (IMPORT-UI-1, B-051).
- Choices that beets plugins add to the terminal prompt (`before_choose_candidate`, e.g. `mbsubmit`): B-052.
- Editing a candidate's tags before import (tag-grid edits after import cover this).
- Several decisions on one screen (queue dashboard, F-REVIEW-QUEUE update).
- Parallel lookups (B-050).

## Open questions
1. ~~Default `mode`?~~ Resolved 2026-11-13 (author): as recommended: `auto`, with a release
   note; both examples set `mode` explicitly (IMPORT-UI-1).
2. ~~Search by artist and album as well as by ID?~~ Resolved 2026-11-13 (author): as
   recommended: yes (IMPORT-UI-9).
3. ~~Singletons and loose tracks?~~ Resolved 2026-11-13 (author): as recommended: quiet
   behavior in M2 (IMPORT-UI-1); item decisions are B-051.
4. ~~Lane state for a skipped album?~~ Resolved 2026-11-13 (author): as recommended: new
   final state `skipped`, counted as done (IMPORT-UI-17).
5. ~~Failed apply?~~ Resolved 2026-11-13 (author): as recommended: the decision stays
   pending with the error, and the user can retry (IMPORT-UI-13).
6. ~~Folder changed between lookup and apply?~~ Resolved 2026-11-13 (author): as
   recommended: refuse with "Look up again" (IMPORT-UI-11).
7. ~~Decision timeout?~~ Resolved 2026-11-13 (author): as recommended: optional
   `decision_timeout` and `on_timeout: skip | asis`, off by default (IMPORT-UI-10).
8. ~~`interactive` vs beets' `timid`?~~ Resolved 2026-11-13 (author): as recommended: keep
   `interactive`, and treat `auto` with `import.timid: yes` as `interactive` (IMPORT-UI-1).

## Tasks
- [x] Backend: lookup `ImportSession` with deferral, `import_decided`, `lookup`; capability `import_decisions`; contract tests with a fixture metadata source (IMPORT-UI-1 to -4, -11).
- [x] Engine/step: `ctx.request_import`, `ImportDecisionStore`, pending lanes and holds; step params `decision_timeout`, `on_timeout` (IMPORT-UI-5, -6, -10).
- [x] App DB `import_decisions`; worker jobs `import_decision`, `import_lookup`; lane rename, hold resolve and settle (IMPORT-UI-11 to -14).
- [x] API routes, queue item kind `import`, events; regenerate schemas and TS client (IMPORT-UI-6 to -9).
- [x] Review queue UI for import decisions; run page hold link; Playwright: weak match → search by ID → import → lane continues (IMPORT-UI-15, -16).
- [x] `skipped` lane state (IMPORT-UI-17, C-LANES amendment): engine, API `LaneStateOut`, UI colors.
- [x] `foobar-style.yaml` uses `mode: auto`; `docs/coverage.md` line 2; S-BEETS-IMPORT and F-REVIEW-QUEUE notes; mark Implemented.
- [x] Supersede other runs' stale decisions for an imported folder (IMPORT-UI-19, B-071).
