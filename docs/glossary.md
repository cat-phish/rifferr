# Glossary

Plain definitions of domain terms used across code, APIs, specs, and UI.
Keep code identifiers and user-facing labels aligned with these names.

| Term | Meaning | Code / Table Name | Notes |
|---|---|---|---|
| Profile | A beets config, a library database, named variables (such as folders) and provider settings. You can have several. | `Profile` in `core/profile.py` | Not a user account. |
| Workflow | A YAML file listing the steps to run, in order. | `Workflow` in `core/workflow/models.py` | Not one execution of it; that is a run. |
| Step | One entry in a workflow, such as "run this tag script". Its `uses:` names the step type. | `StepSpec` in `core/workflow/models.py` | Not the code that does the work; that is the step type, a plugin. |
| Run | One execution of a workflow against a profile. It can be resumed and undone. | | Not the workflow file. |
| Trigger | What starts a run: folder watch, schedule, webhook or a person. Declared under `on:`. | `triggers/` | Not a step. |
| Lane | One album's path through a run. A lane waiting for review does not stop the others. | | Not a thread or process. |
| Batch step | A step with `batch:`. Albums that reach it wait (are parked) and the step later runs once for all parked albums, also from different runs, so slow tools like ReplayGain can use several CPU cores. | `batch:` in workflow YAML | ADR-001, spec F-BATCH-STEPS (approved); declaring and parking are built, running a batch is not yet. Not a run-level step. |
| Parked lane | A lane waiting at a batch step for the batch to run. Its run is `waiting_batch` unless another of its lanes waits for review. | hold kind `batch` | Needs no person; never in the review queue. |
| ChangeSet | A proposed list of field changes (old value, new value) and file operations. All edits go through one. | `ChangeSet` in `core/changeset.py` | Not applied yet when proposed. |
| Journal | The append-only record of applied changes with their old values. Undo reads it. | `JournalEntry` in `core/changeset.py` | Not the run log. |
| Review queue | Changes and decisions waiting for a person. | | Not an error list. |
| Library backend | The interface between Rifferr and a music library. beets is the main one. | `LibraryBackend` in `backends/base.py` | Not beets itself. |
| Worker | A separate process per profile that runs jobs, because beets keeps one global config per process. | `worker/` | Not the API server. |
| Trust | Your approval of a workflow's exact content, required before its shell or Python steps run. | `trust.py` | Not carried over when the file changes. |
| Search name | An album's name with the suffixes the workflow adds (such as " (Vinyl)") removed, used only to search: search links, automatic cover search and the cover picker. The patterns come from the profile's workflows and an optional `search.album_strip` list. | | Planned (B-237). Never written to tags. |
| Adopt names | File-name patterns (`covers.search` option `adopt_names`, default `cover.*`, `folder.*`) that decide which image already in an album folder may become the album's cover without review. The image must also pass the cover size and shape filters. | `adopt_names` on `covers.search` | Planned (grill 2026-12-20, B-247/B-248). Not the `local` provider's `patterns`, which only decide which folder images are listed as candidates. |
| Edition review | A review card that asks the person to give an imported album and its copies already in the library different album titles (for example "(Deluxe)"), before the album moves. Holds only that album's lane. | `library.editions` with `scope: run` | Planned (grill 2026-12-20, B-227). Not the duplicate import decision (Keep both / Skip), which comes earlier. |
| Pending library rename | A rename of an album already in the library that a lane carries until its final move, so the library album's tag change and its folder move are applied together. | LIBRARY-MOVE-20 | Used by artist variants; planned for edition renames (B-227). Not applied if the lane never reaches the move. |
