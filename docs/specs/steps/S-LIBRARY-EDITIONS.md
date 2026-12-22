# S-LIBRARY-EDITIONS: `library.editions` step: find duplicate albums and propose distinguishing titles
Status: Implemented
Milestone: M5

## Context
F-EDITION-COMPARE tells copies apart when a new import hits a duplicate. The library may
already hold such pairs: imports from before Rifferr, copies kept with `keep`, or albums
renamed later. The author wants to run this by hand over the library, as a workflow started from the UI
like `in-place-tidy`, not on a schedule (2026-12-03). This step runs the same comparison
over the library's duplicate groups and proposes album-title ChangeSets. It needs nobody
watching while it runs (non-negotiable 6); the proposals wait in the review queue.

## Behavior
- LIBRARY-EDITIONS-1: The step MUST find groups with the backend's read-only
  `find_duplicates(query=with.query)` (LIBRARY-HUB-5), up to `with.limit` groups (default
  200). It MUST NOT import beets or read the library any other way. With `match: exact`,
  groups are beets' key (album artist + album, case-folded). With `match: loose` (the
  default), they are the groups of LIBRARY-EDITIONS-7. (Amended 2026-12-22: with
  `scope: run` the step instead opens an Edition review per run album, and the named
  `move_with` step renames the library copies; see F-EDITION-RENAMES -1 .. -7.)
- LIBRARY-EDITIONS-7: Loose matching MUST be a pure function in `rifferr.core.editions`.
  The backend gives it album ids, `albumartist`, `album` and `mb_releasegroupid`, and
  returns its groups through a new `find_duplicates(by="loose", loose=<LooseMatch>)` scope.
  Two albums of the same album artist (case-folded, exact otherwise) MUST be in one group
  when any of these holds:
  - they share a non-empty `mb_releasegroupid`;
  - their normalized titles are equal;
  - one normalized title's tokens are all in the other's, and the shorter has at least
    `min_tokens` tokens (default 2);
  - with `ratio` set, difflib's similarity of the normalized titles is at least `ratio`.
  Normalizing case-folds the title (NFKC), removes every match of the rules' `ignore`
  regexes, turns every character that is not a letter or digit into a space, and drops
  apostrophes before that so "Baby's" equals "Babys". Groups are connected: if A matches B
  and B matches C, all three are one group. The ignore regexes are the user's (non-negotiable
  1), in the rules file's `loose:` section.
- LIBRARY-EDITIONS-8: Only a group whose albums share one non-empty `mb_releasegroupid`, or
  whose titles are equal once normalized (LIBRARY-EDITIONS-7), is compared and may get
  renames. A group matched only by the token rule or `ratio` (titles differ, e.g. an EP and
  a compilation holding it) MUST be reported as a *possible duplicate* ("titles differ"),
  never renamed (author, 2026-12-03). A compared group where no signal tells the copies apart
  MUST also be reported as a possible duplicate. Possible duplicates go with their albums and
  paths in the step's log and summary (`possible_duplicates`); the step proposes nothing for
  them.
- LIBRARY-EDITIONS-2: For each group it MUST gather facts (EDITION-COMPARE-4) and run
  `compare` (EDITION-COMPARE-1) with the step's `rules` (default: the profile's
  `editions.rules`). The first album by id is the subject; the order doesn't change the
  result, because each copy is judged against all the others (EDITION-COMPARE-3).
- LIBRARY-EDITIONS-3: For each copy with a suggested suffix the step MUST propose one
  album-title ChangeSet (`album` + suffix). These are ordinary step proposals
  (`ctx.propose`), held for review by default (`apply: review`). Copies without a suffix are
  left alone.
- LIBRARY-EDITIONS-4: With `with.ai` set to `unsure` or `always` (default `off`), the step
  MUST ask the `edition.compare` AI task for groups whose verdict is unsure (`unsure`), or for
  every group (`always`). An AI label replaces the rules suggestion for that copy. Any
  ChangeSet built from an AI answer MUST have `ai_input` set and MUST be held for review even
  if the step says `apply: auto` (non-negotiable 4). With `with.ai` not `off`, `apply: auto`
  MUST be a validation error.
- LIBRARY-EDITIONS-5: A copy whose album already ends with its suggested suffix MUST get
  no proposal. A group in which every copy already ends with a distinguishing suffix from
  the rules MUST be skipped as told apart. (Different titles alone don't count: loose
  groups have different titles by definition.)
- LIBRARY-EDITIONS-6: The step MUST log one line per group (key, verdict, proposals) and
  emit `run.step.progress` events. It is cancellable between groups. It MUST end
  `succeeded` with a count summary, also when it found nothing. A facts or AI error on one
  group MUST be a warning for that group, not a failed step.

## Interfaces
```yaml
- id: editions
  uses: library.editions
  apply: review                 # default; auto only with ai: off
  with:
    query: ""                   # beets query narrowing the albums, optional
    rules: rules/editions.yaml  # optional, defaults to the profile's editions.rules
    ai: off                     # off | unsure | always
    match: loose                # exact | loose (LIBRARY-EDITIONS-7)
    limit: 200
```
Result summary: `{groups: int, proposed: int, unsure: int, skipped: int,
possible_duplicates: int, warnings: int}`.
```yaml
# rules/editions.yaml, loose section
loose:
  ignore:                       # removed from titles before comparing
    - '\s*[(\[](ep|e\.p\.|single|lp)[)\]]\s*$'
    - '\s+(ep|e\.p\.)\s*$'
  min_tokens: 2
  ratio: null                   # e.g. 0.9 for difflib similarity; off by default
```
Loose groups from the author's library (2026-12-03), all found by the token rule after
normalizing:
- "City Baby's Revenge" ~ "City Babys Revenge";
- "29:29 Split Vision (EP)" ~ "29:29 Split Vision";
- "Demolition War E.P. (EP)" ~ "Demolition War 1-3";
- "Time Flies + Rats" ~ "Time Flies... But Aeroplanes Crash / Rats".
Subhumans and The Subhumans stay apart: their album artists differ.

## Examples
`examples/workflows/editions-check.yaml`: no trigger, started with New run (like
`in-place-tidy`). One `library.editions` step with `ai: off`, then a `notify` step that says
how many renames and possible duplicates wait.

## Extensibility
Everything about signals and labels is the rules file's (F-EDITION-COMPARE). The step only
picks the groups and proposes.

How it fits the engine (2026-12-03):
- The step is a `selects` step, like `library.select`: the albums it proposes on become the
  run's lanes, so the run waits in review for them. It loads those albums with the new
  public `StepContext.library_albums(ids)` (non-negotiable 7: no private hook).
- `apply: auto` with `ai` on is refused at validation through a new optional step-type
  attribute, `auto_problem(with) -> str | None`.
- The engine now holds every ChangeSet proposed with `ai_input` for review, whatever the
  step's `apply` (non-negotiable 4), so AI renames never auto-apply.
- Facts come from the new `LibraryBackend.edition_facts(album, rules)`; the step reads no
  files itself.

## Security & safety
- Read-only except for the ChangeSets, which go through the engine and the journal.
- AI-sourced ChangeSets are always reviewed.
- The facts gathering bounds of EDITION-COMPARE-4 apply.

## Non-goals
- Merging or deleting duplicates.
- Duplicate items (singletons): only `by="album"`.

## Open questions
0. Loose matching may group albums that only share words ("Live" and "Live in London").
   Proposed: `min_tokens: 2` and the review step catch it; nothing is renamed without review.
1. Should a rejected rename be remembered, so the next manual run doesn't propose it again?
   This draft proposes it again. That matters less now that runs are manual (2026-12-03).

## Tasks
- [x] Loose grouping in `core/editions.py` with tests on the four pairs above; the
      `loose` scope in `find_duplicates` (beets and fake backends).
- [x] `steps/library_editions.py` and its entry point; tests per behavior against
      `FakeBackend.find_duplicates`.
- [x] `examples/workflows/editions-check.yaml`; `rifferr validate` passes.
- [x] Regenerate the step schema.
