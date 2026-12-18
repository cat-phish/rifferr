# ADR-001: Batch steps run once for albums from several runs

- **Date:** 2026-12-15
- **Status:** Accepted (2026-12-15, with F-BATCH-STEPS)

## Context
Each album folder that lands in `incoming` starts its own run, and one worker
per profile runs one job at a time. After a person decides a review, the
album's run resumes and runs every following step at once. Slow steps such as
ReplayGain (`beets.command` running `beet replaygain -a`) then block the next
decision and new imports for tens of seconds per album.

beets' ReplayGain plugin already analyses albums on several threads
(`replaygain.threads`, default: CPU count), but it splits work per album. A
call for one album uses one core. Our runs almost always hold one album, so
the threads are never used.

Until now a step pass only ever covered lanes of one run (C-LANES LANES-3).

## Decision
A step may set `batch:`. Lanes that reach it are parked (hold kind `batch`)
instead of running it. Later, the worker runs the step once for the parked
albums of **all runs** at that step, in chunks, and then each album continues
in its own run. A batch starts when the profile has no queued jobs and either
nothing waits for review or nobody has made a change for `idle_after`, or when
a person presses Run now. Only step types that declare support may be batched
(first: `beets.command` and `shell` with `per: album`).

Separately, the worker claims `run` jobs whose next step comes earliest in the
workflow first, so albums reach review before slow late steps run.

Amended 2026-12-18 (author): the earliest-step-first order is removed. On a backlog of
178 albums it held every imported album back until all of them were imported, and the
batch gains nothing from it, because a batch only starts when no jobs are queued. Runs
are claimed oldest first again (F-BATCH-STEPS BATCH-STEPS-17).

## Alternatives Considered
- **Run lanes or workers in parallel (B-050):** gives parallelism for every
  step, but beets keeps the library in one SQLite file, and concurrent writers
  have already caused "database is locked" (B-079). Much larger change.
- **Only reorder jobs (earliest step first):** keeps reviews flowing, but
  ReplayGain still runs one album on one core at a time.
- **Batch any step type:** tag scripts and covers would need ChangeSets that
  span runs. Not needed for the slow steps we have.

## Consequences
- The engine gains a pass that spans runs. Each album's step record, outputs
  and change log must still be attributed to its own run (C-LANES LANES-4,
  S-BEETS-COMMAND). This is the hard part, and it is expensive to undo once
  step types depend on it.
- Runs get a new state, `waiting_batch`, which API clients must handle.
- A batched step's results depend on which other albums were parked with it
  only in timing, never in content; a step type that can't promise that must
  not declare batch support.
- Parallel lanes (B-050) stay possible later, independently of this.
