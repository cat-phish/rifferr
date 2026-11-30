# F-IN-PLACE: Workflows that work on albums already in the library
Status: Approved
Milestone: M5

## Context
The author wants to bring an existing large library into Rifferr without importing it
through the import workflow (author, 2026-11-30). The fast route is beets itself:
`beet import -A -C -W` (no autotag, no copy or move, no writes) builds the library database
from the tags already in the files. Those albums then lack what the import workflow's steps
set: `albumkind`, the copied original dates, genre buckets, album-artist labels ("Split",
"Collaboration"), covers, ReplayGain. The author wants to run the same scripts and steps
on the library in place, on all of it or in batches, with review and confirmation where a
step asks for them.

Today every step works only on the albums its own run imported. The selection is
`Selection.for_run` (albums whose `rifferr_run` marker is the run's id, C-BACKEND), and
lanes come from that selection (LANES-1). An in-place run needs a different source of
albums. Everything after that (lanes, review, holds, journal, undo, notifications) stays
as it is. So this is a workflow, not a separate "run a script" screen (the author's
suggestion). Unattended first (CLAUDE.md 6): an in-place run can be scheduled, and anything
that needs a person waits in the review queue for that album only.

Architecture: §2a (lanes), §8 (backend selection).

## Behavior
Selecting albums:
- IN-PLACE-1: A new run-level step `library.select` MUST pick existing library albums with
  a beets query (`query`, album scope). It MUST sort them by `order` (a beets sort, default
  `added+`) and keep the first `limit`. It MUST NOT change any album or file. Its outputs
  are `selected` (count), `matched` (count before `limit`) and `busy` (count, -4).
- IN-PLACE-2: `limit` MUST default to 200 (author, 2026-11-30). `all: true` takes every
  match instead, and `limit` with `all` is a validation error. So a schedule trigger never
  takes the whole library unless the workflow says so. `limit` is a positive integer up to
  10000.
- IN-PLACE-3: Each selected album MUST become a lane at the step after `library.select`
  (C-LANES). The engine MUST take an in-place run's albums from its lanes, not from
  `Selection.for_run`. `rifferr_run` is not changed, so the album keeps the id of the run
  that imported it. LANES-1 for an in-place run creates no lanes beyond the selected
  ones. LANES-12 (album gone) still applies.
- IN-PLACE-4: An album that has an unfinished lane in another run (`active` or `waiting`)
  MUST NOT be selected. It counts as `busy` and its label goes to the step log. So an
  import run and an in-place run never hold the same album.
- IN-PLACE-5: A workflow MUST have at most one `library.select` step, and it MUST be the
  first step that creates lanes. A workflow with both `library.select` and `beets.import`
  MUST be a validation error. A called workflow (S-WORKFLOW-CALL) MUST NOT contain
  `library.select`.

Batches:
- IN-PLACE-6: Batching MUST work with queries only, without hidden state. The workflow's
  own steps set a field when they are done with an album, and the next batch's query skips
  albums with that field. For example the example workflow's last step sets
  `rf_tidied: <date>`, and its query is `^rf_tidied::.`. A run with `selected: 0` MUST end
  `succeeded` and log "nothing to do".

Running:
- IN-PLACE-7: An in-place run MUST start like any other run: "Start run" with vars,
  `rifferr run <workflow> --var query=…`, or a `schedule` trigger. `{{ run.input }}` is
  empty. `watch` and `webhook` triggers MUST be a validation error for a workflow with
  `library.select`, because they give an input folder.
- IN-PLACE-8a: `library.move` MUST be allowed in an in-place run (author, 2026-11-30). It
  moves the selected albums to the profile's path formats with its usual review per album,
  journal and undo. The example workflow doesn't use it.
- IN-PLACE-8: Every later step MUST act on the lanes' albums as in an import run.
  `tags.script`, `tags.choose`, `covers.search`, `covers.resize`, `review`, `shell`,
  `beets.command`, `library.move` and `workflow.call` all keep their own `apply`, review and
  hold rules. ChangeSets are journaled, and `undo_run` reverts the in-place run's changes
  only.
- IN-PLACE-9: The workflow page (UI-REFRESH-23) MUST show an in-place workflow like any
  other: a Pipeline tab with one stage per step and Runs. It has no Inbox tab. "Start run"
  shows the `library.select` query and limit as fields (from vars), and the match count
  before starting: `GET /api/profiles/{p}/library?query=` already gives it.

UI shortcut:
- IN-PLACE-10: The Scripts page MUST offer "Run on library…" for a script only when that
  script is switched on for it (author, 2026-11-30: per script, since some scripts are more
  destructive than others). The switch is per profile and per script file, off by default,
  shown on the script's row and editor page, and stored in the profile settings as
  `scripts.run_on_library: [<script path>, …]`. The dialog takes a query and a limit
  (default 200), shows the match count, and starts an in-place run of the script:
  `library.select` then `tags.script` with `apply: review`, so every album's changes wait in
  review. That run has no workflow file. It shows on the Runs page under the script's name.
  Its trust is the script's own (a tag script needs no trust, S-TAGSCRIPT). The route MUST
  refuse (`409 not_enabled`) a script that isn't switched on.

## Interfaces
```yaml
# step
- id: select
  uses: library.select
  with:
    query: "{{ vars.query }}"   # beets query, album scope
    limit: 200                   # or all: true
    order: added+                # beets sort, optional
```
```
outputs: {selected: int, matched: int, busy: int}
event run.step.log  "busy: <label> (run <id>)" per skipped album
setting:    scripts.run_on_library: list[str] = []   (profile; script paths switched on)
POST /api/profiles/{p}/scripts/{path}/run-on-library {query, limit?} -> 202 {run_id}
validation: library.select + beets.import; library.select in a called workflow;
            no limit and no all; watch/webhook trigger with library.select
```
Engine: a run whose workflow has `library.select` is an in-place run (stored in the job
payload). `_discover` and `_selection` use the lanes' album ids, not `Selection.for_run`.

## Examples
`examples/workflows/in-place-tidy.yaml`, after `beet import -A -C -W ~/Music`:
```yaml
name: in-place-tidy
description: Bring albums imported as-is up to the import workflow's tags, in batches.
vars:
  query: {description: Albums to tidy, default: "^rf_tidied::."}
  limit: {description: Albums per run, default: "200"}
  copy_added: {description: "Copy beets' added date into date_added", default: "no"}
triggers:
  - {kind: schedule, cron: "0 3 * * *"}   # optional: a nightly batch
steps:
  - id: select
    uses: library.select
    with: {query: "{{ vars.query }}", limit: "{{ vars.limit }}"}
  - id: release-suffixes
    uses: workflow.call
    with: {workflow: release-suffixes}
  - id: album-kind          # as in foobar-style: review when unsure
    uses: tags.choose
    with: {...}
  - id: genre-bucket
    uses: tags.choose
    with: {...}
  - id: art
    uses: covers.search
    with: {...}
  - id: final-write         # one review per album, then tags are written
    uses: review
  - id: done
    uses: tags.script
    apply: auto
    with: {actions: [{set: {rf_tidied: "%time{$added,%Y-%m-%d}"}}]}
```
With `copy_added: "yes"` (off by default; the author's profile sets it), a step before
`done` copies beets' `added` into `date_added`, so albums brought in with `-A` get the
DATE ADDED tag of the day beets first saw them.

Run 1 selects 200 albums that have no `rf_tidied`. Albums waiting in review keep their
lanes. The next night's run skips them (busy, -4) and takes the next 200.

## Extensibility
`library.select` is a built-in step type using the public step API (CLAUDE.md 7). Its
selection goes through `LibraryBackend.query` only (C-BACKEND), so another backend gets it
for free. A plugin step can't create lanes from a query itself. That stays with this step.

## Security & safety
- `library.select` changes nothing. Changes come from later steps, as ChangeSets with the
  journal (CLAUDE.md 3), or from trusted `shell`/`beets.command` steps.
- The trust rules don't change. A workflow with `shell` or `beets.command` steps needs
  trust, as any workflow does.
- -2 keeps a schedule from taking the whole library unless the workflow says `all: true`.
  The safety report MUST list `library.select` with `all: true` as a wide selection.
- -4 keeps two runs from proposing changes to one album at the same time.

## Non-goals
- Importing the existing library (`beet import -A -C -W` does that; docs only).
- A Rifferr-side "already processed" register: batches use fields and queries (-6).
- Item-level selection (singletons, B-051).
- Running steps on albums of a finished import run again (that's LANE-RETRY).

## Open questions
1. ~~"Run on library…" on the Scripts page?~~ Yes, switched on per script, off by default
   (author, 2026-11-30), -10.
2. ~~`library.move` in an in-place run?~~ Allowed; the example doesn't use it (author,
   2026-11-30), -8a.
3. ~~A default `limit`?~~ 200 (author, 2026-11-30), -2.
4. ~~`date_added` from beets' `added`?~~ Not by default. The example has a `copy_added` var,
   off by default, and the author's profile turns it on (author, 2026-11-30), Examples.
5. ~~Getting-started section?~~ Yes: "Bring an existing library in" (author, 2026-11-30),
   Tasks.

## Tasks
- [ ] `library.select` step: query, order, limit/all, busy check, outputs (-1, -2, -4)
- [ ] engine: in-place runs take albums from lanes, not `for_run` (-3)
- [ ] validation: one select, no import, not in called workflows, triggers (-5, -7)
- [ ] safety report: `all: true` listed (Security)
- [ ] Start run form: query/limit fields and match count (-9)
- [ ] Scripts page "Run on library…" and the per-script switch (-10)
- [ ] `examples/workflows/in-place-tidy.yaml` with `copy_added` (-6, Examples)
- [ ] docs/getting-started.md: "Bring an existing library in" (`beet import -A -C -W` with
      the profile's `BEETSDIR`, then `in-place-tidy`)
- [ ] tests for each behavior ID; Playwright: start an in-place run, review one album
