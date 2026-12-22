# OVERVIEW: Rifferr overview and spec index
Status: Draft
Milestone: M0

## Context
Derived from [docs/architecture.md](../architecture.md). The architecture
doc is the seed; each section becomes, or is refined by, a spec below. When a
spec and the architecture doc disagree, the Approved spec wins and the
architecture doc is updated to match.

## Conventions
- Spec files: `docs/specs/core/C-<NAME>.md`, `docs/specs/steps/S-<NAME>.md`,
  `docs/specs/features/F-<NAME>.md`. The first line is `# <ID>: Title`, where `<ID>`
  equals the filename stem.
- Behavior IDs drop the category prefix: spec `S-TAGSCRIPT` has behaviors
  `TAGSCRIPT-1`, `TAGSCRIPT-2`, … Each is written at the start of a list item
  in `## Behavior` (`- TAGSCRIPT-4: The evaluator MUST …`).
- Tests reference behaviors with underscores: `test_TAGSCRIPT_4_replace_regex_multivalue`,
  so `uv run pytest -k TAGSCRIPT_4` selects them.
- Only humans set Status to Approved.
- Lookup and checks: `python3 scripts/spec.py --help`.

## Spec index
A row gets a link once its spec file exists. Build order: [docs/roadmap.md](../roadmap.md).

| ID | Title | Arch § | Milestone | Status |
|---|---|---|---|---|
| [C-PROFILE](core/C-PROFILE.md) | Profiles, variables, credential references | 2 | M0 | Implemented |
| [C-WORKFLOW](core/C-WORKFLOW.md) | Workflow YAML schema, steps, interpolation | 2 | M0 | Implemented |
| [C-BACKEND](core/C-BACKEND.md) | LibraryBackend protocol, snapshots, capabilities | 8 | M0 | Implemented |
| [C-RUN](core/C-RUN.md) | Run state machine, events | 2, 2a | M0 | Implemented |
| [C-LANES](core/C-LANES.md) | Lanes: per-album progress through a run | 2a | M2 | Implemented |
| [C-CHANGESET](core/C-CHANGESET.md) | ChangeSet model and apply/review policy | 2 | M1 | Implemented |
| [C-JOURNAL](core/C-JOURNAL.md) | Journal and undo | 2 | M1 | Implemented |
| [S-BEETS-IMPORT](steps/S-BEETS-IMPORT.md) | `beets.import` step | 3, 8 | M0 | Implemented |
| [S-SHELL](steps/S-SHELL.md) | `shell` step (M1: `emits: changes`) | 5 | M1 | Implemented |
| [S-BEETS-COMMAND](steps/S-BEETS-COMMAND.md) | `beets.command` step | 3 | M1 | Implemented |
| [S-BEETS-ADOPT](steps/S-BEETS-ADOPT.md) | `beets.adopt` step: existing music in as is | 3 | M5 | Implemented |
| [S-TAGSCRIPT](steps/S-TAGSCRIPT.md) | `tags.script` step and action set | 4 | M1 | Implemented |
| [S-REVIEW](steps/S-REVIEW.md) | `review` gate step | 3 | M1 | Implemented |
| [S-NOTIFY](steps/S-NOTIFY.md) | `notify` step and notification rules | 2a, 3 | M2 | Implemented |
| [S-FILES-CLEANUP](steps/S-FILES-CLEANUP.md) | `files.cleanup` step | 3 | M2 | Implemented |
| [S-SUBWORKFLOW](steps/S-SUBWORKFLOW.md) | `workflow` (call another workflow) step | 3 | M2 | Implemented |
| [S-LIBRARY-PRUNE](steps/S-LIBRARY-PRUNE.md) | `library.prune` drops library entries whose files are gone | 3, 8 | M2 | Implemented |
| [S-COVERS-SEARCH](steps/S-COVERS-SEARCH.md) | `covers.search` step and provider protocol | 6 | M3 | Implemented |
| [S-COVERS-RESIZE](steps/S-COVERS-RESIZE.md) | `covers.resize` step | 5, 6, 8 | M3 | Implemented |
| [S-AI-TAG](steps/S-AI-TAG.md) | `ai.tag` step: AI-proposed field values as ChangeSets | 7 | M4 | Implemented |
| [S-LIBRARY-MOVE](steps/S-LIBRARY-MOVE.md) | `library.move` step: journaled rename, move and copy | 2, 3, 8 | M5 | Implemented |
| [S-LIBRARY-EDITIONS](steps/S-LIBRARY-EDITIONS.md) | `library.editions` finds duplicates and proposes album titles | 7, 8 | M5 | Implemented |
| [C-TEMPLATE-FUNCTIONS](core/C-TEMPLATE-FUNCTIONS.md) | Rifferr template functions in beets templates | 1, 4 | M5 | Implemented |
| [C-FILE-TAGS](core/C-FILE-TAGS.md) | Flexible attributes written as file tags | 1, 8 | M5 | Implemented |
| [C-ALBUM-FACTS](core/C-ALBUM-FACTS.md) | Computed album facts in templates and conditions | 4 | M5 | Implemented |
| [C-FOLDER-FACTS](core/C-FOLDER-FACTS.md) | Album facts from the files in an album's folder | 4 | M5 | Implemented |
| [C-TEMPLATE-CONDITIONS](core/C-TEMPLATE-CONDITIONS.md) | Template conditions on tag-script actions | 4 | M5 | Implemented |
| [C-AI-CORE](core/C-AI-CORE.md) | Shared AI core: providers, tasks, validation, cache | 7 | M4 | Implemented |
| [S-TAGS-CHOOSE](steps/S-TAGS-CHOOSE.md) | `tags.choose` step: a review with choices | 2a, 3 | M5 | Implemented |
| [F-DEV-TOOLING](features/F-DEV-TOOLING.md) | Project skeleton, checks, CI, fixtures | 9, 10 | M0 | Verified |
| [F-SECURITY](features/F-SECURITY.md) | Host/Origin checks, local token, remote auth, workflow trust | 8 | M0 | Implemented |
| [F-API](features/F-API.md) | HTTP API and SSE event stream | 8 | M0 | Implemented |
| [F-CLI](features/F-CLI.md) | `rifferr serve`, `run`, `validate` | 9 | M0 | Implemented |
| [F-WORKER](features/F-WORKER.md) | Worker process per profile and IPC | 8 | M0 | Implemented |
| [F-UI-SHELL](features/F-UI-SHELL.md) | UI shell and run log | 11 | M0 | Implemented |
| [F-TAG-GRID](features/F-TAG-GRID.md) | Library and tag grid (script preview: S-TAGSCRIPT) | 4 | M1 | Implemented |
| [F-REVIEW-QUEUE](features/F-REVIEW-QUEUE.md) | Review queue UI and dashboard | 2a | M1 | Implemented |
| [F-TRIGGERS](features/F-TRIGGERS.md) | watch, schedule, webhook triggers; dedup; concurrency | 2a | M2 | Implemented |
| [F-IMPORT-UI](features/F-IMPORT-UI.md) | Import decisions (auto/interactive beets.import) in the review queue | 2a, 3, 8 | M2 | Implemented |
| [F-READ-ORDER](features/F-READ-ORDER.md) | Request order for superseded read-only queries (B-054) | 8 | M2 | Implemented |
| [F-DASHBOARD](features/F-DASHBOARD.md) | Queue dashboard: inbox, runs in progress, review, recent imports with undo | 2a | M2 | Implemented |
| [F-UI-REFRESH](features/F-UI-REFRESH.md) | Status colors, compact review cards and album-grouped queue | 2a | M2 | Implemented |
| [F-COVER-PICKER](features/F-COVER-PICKER.md) | Cover search UI | 6 | M3 | Implemented |
| [F-AI-SUGGEST](features/F-AI-SUGGEST.md) | AI suggestions on a choice review | 7 | M4 | Implemented |
| [F-SETTINGS](features/F-SETTINGS.md) | Settings page, AI section first | 7 | M4 | Implemented |
| [F-AI-SAFETY-REVIEW](features/F-AI-SAFETY-REVIEW.md) | Advisory AI review before trusting a workflow | 8 | M4 | Implemented |
| [F-WORKFLOW-EDIT](features/F-WORKFLOW-EDIT.md) | Edit workflow YAML in the browser | 1, 8 | M4 | Implemented |
| [F-REVIEW-ASK](features/F-REVIEW-ASK.md) | Ask a question on a choice review | 7 | M5 | Implemented |
| F-AI-CHAT | Chat panel and tools | 7 | M4 | Planned |
| [F-ALBUM-EDIT](features/F-ALBUM-EDIT.md) | Edit several album or track fields together | 4, 8 | M5 | Implemented |
| [F-ARTIST-VARIANTS](features/F-ARTIST-VARIANTS.md) | Catch variant spellings of an artist | 4, 8 | M5 | Implemented |
| [F-BATCH-STEPS](features/F-BATCH-STEPS.md) | Batch steps across runs; earliest-step-first job order | 2, 2a | M5 | Implemented |
| [F-CHOICE-GROUPS](features/F-CHOICE-GROUPS.md) | Decide choice reviews by album artist; matching tracks on a card | 2a, 4 | M5 | Implemented |
| [F-CHOICE-MEMORY](features/F-CHOICE-MEMORY.md) | Remembered choices, current values and AI on group cards | 2a, 4, 7 | M5 | Implemented |
| [F-CHOICE-SCOPE](features/F-CHOICE-SCOPE.md) | "No change" choice options; match counts and highlights on choice cards | 2a, 4 | M5 | Implemented |
| [F-COVER-ADOPT](features/F-COVER-ADOPT.md) | Safe local cover adoption and cover file extensions | 6, 8 | M5 | Implemented |
| [F-COVER-SIZES](features/F-COVER-SIZES.md) | Resolve real pixel dimensions for cover search candidates | 6 | M5 | Implemented |
| [F-EDITION-COMPARE](features/F-EDITION-COMPARE.md) | Tell duplicate copies apart and propose album titles | 6, 7, 8 | M5 | Approved |
| [F-EDITION-RENAMES](features/F-EDITION-RENAMES.md) | Edition review during imports and rename on move conflict | 2a, 3, 8 | M5 | Implemented |
| [F-FIELD-SUGGEST](features/F-FIELD-SUGGEST.md) | Value suggestions for text and list tag fields | 4, 8 | M5 | Implemented |
| [F-GENRE-FETCH](features/F-GENRE-FETCH.md) | Fetch genres for a choice review without AI | 4 | M5 | Draft |
| [F-IMPORT-EXTRAS](features/F-IMPORT-EXTRAS.md) | Import matches with files the release doesn't list | 2a, 8 | M5 | Implemented |
| [F-IN-PLACE](features/F-IN-PLACE.md) | Run workflows on albums already in the library | 2, 8 | M5 | Implemented |
| [F-LANE-RETRY](features/F-LANE-RETRY.md) | Show where a failed album is and retry it from the failed step | 2, 2a | M5 | Implemented |
| [F-LIBRARY-HUB](features/F-LIBRARY-HUB.md) | Library hub, fast browsing, read-only DB resilience and library actions | 4, 8 | M5 | Implemented |
| [F-PACKAGING](features/F-PACKAGING.md) | PyPI package with the frontend, Docker image | 8, 10 | M5 | Approved |
| [F-REVIEW-AUDIO](features/F-REVIEW-AUDIO.md) | Play an album's tracks on its review card | 2a, 8 | M5 | Implemented |
| [F-REVIEW-CONTEXT](features/F-REVIEW-CONTEXT.md) | Show why a ChangeSet was proposed and which album it affects | 2, 4 | M5 | Implemented |
| [F-REVIEW-POLISH](features/F-REVIEW-POLISH.md) | Review-card readability, opt-in grouping, multi-list search links, and final-write polish | 2a, 3, 6 | M5 | Implemented |
| [F-SEARCH-LINKS](features/F-SEARCH-LINKS.md) | Search links on review fields and settings to manage them | 2, 6 | M5 | Implemented |
| [F-UNDO-STEP](features/F-UNDO-STEP.md) | Undo a review decision or send an album back to an earlier step | 2, 2a | M5 | Implemented |

## Open questions
- Carried over from architecture §12 until each lands in a specific spec.
