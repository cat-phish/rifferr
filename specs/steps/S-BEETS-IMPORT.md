# S-BEETS-IMPORT: `beets.import` step (quiet mode) and first BeetsBackend slice
Status: Implemented
Milestone: M0

## Context
`beets.import` imports a folder into the profile's beets library (architecture
§3). Import is one of the few places beets is used in-process, because the CLI
asks import questions as terminal prompts (§8 "BeetsBackend"). M0 implements
`mode: quiet` only, plus the parts of `BeetsBackend` needed for it and for
`query`/`evaluate`/`matches`. `auto` and `interactive` arrive with
F-IMPORT-UI in M2. Prior art: beets-flask's `ImportSession` subclass (MIT).

## Behavior
- BEETS-IMPORT-1: `rifferr.backends.beets` MUST be the only package that imports `beets` (enforced by DEV-TOOLING-4), and MUST load beets configuration and plugins from the profile's `beetsdir` inside the worker process only.
- BEETS-IMPORT-2: Config and plugin loading MUST live in one module (`backends/beets/config.py`) and be covered by contract tests, because it uses semi-internal beets functions.
- BEETS-IMPORT-3: The step's `with.path` (templated) MUST be an existing directory; otherwise the step fails with a clear message before beets is called.
- BEETS-IMPORT-4: `mode: quiet` MUST import using the user's beets importer settings with quiet behavior (`quiet_fallback` as configured by the user), never prompting. `with.options` MAY override these importer options for this import only: `copy`, `move`, `link`, `hardlink`, `reflink`, `write`, `autotag`, `quiet_fallback`, `duplicate_action`, `incremental`. Any other key MUST be a validation error. Overrides MUST apply in memory and never be written to the beets config.
- BEETS-IMPORT-5: Every album imported by the step MUST get the flexible attribute `rifferr_run=<run_id>`, so later steps' default selection finds it (BACKEND-5).
- BEETS-IMPORT-6: The step MUST emit one `run.step.log` event per album decision (imported, skipped with reason, duplicate) and finish with outputs `imported`, `skipped` and `duplicates` (counts).
- BEETS-IMPORT-7: Each album beets skips in quiet mode MUST produce a `run.step.import.skipped` event with `path` and `reason`; skips MUST NOT fail the step.
- BEETS-IMPORT-8: `with.mode` values `auto` and `interactive` MUST be validation errors in M0, naming M2.
- BEETS-IMPORT-9: `BeetsBackend.query`, `evaluate` and `matches` MUST use beets' own query parser and `evaluate_template`, so conditions and templates behave exactly as in beets, including plugin template functions.
- BEETS-IMPORT-10: `BeetsBackend.command_env` MUST return `BEETSDIR` for the profile, so `beet` subprocesses use the same config.
- BEETS-IMPORT-11: `BeetsBackend` MUST pass the backend contract suite (BACKEND-8) for the capabilities it declares.
- BEETS-IMPORT-13: `with.set` values (after `{{ }}` interpolation, no beets templates) MUST be applied to imported albums through beets' `import.set_fields`.
- BEETS-IMPORT-14: `BeetsBackend` MUST open the beets `Library` for each backend call and close it afterwards, never holding it between calls, so `beet` subprocesses started by other steps don't compete for SQLite write locks.
- BEETS-IMPORT-14a: A backend call MUST wait at least 30 s for a lock another process holds on the library database (beets' `timeout`, default 5 s, when larger) before failing, so a `beet` subprocess or the read-only worker can't crash a run with `database is locked` (B-079).
- BEETS-IMPORT-14b (added 2026-12-06, approved by the author): `LibraryBackend.session()` MAY keep one open `Library` per thread for the length of one step run (`tags.script`, `tags.choose`, `covers.search`), one tag-script preview, or one `plan_moves` call. It is re-entrant, and no SQLite transaction stays open between calls, so another process can still take the write lock at once (the reason for -14). A session never spans a `beets.command` or `shell` step. Outside a session, -14 applies unchanged. Parsed queries are kept for the session only, because beets fixes relative dates (`added:-1w..`) when it parses.
- BEETS-IMPORT-15: The package MUST register a `rifferr.backends` entry point `beets` whose factory refuses a profile without `beets.beetsdir` (PROFILE-8).
- BEETS-IMPORT-16: The import MUST run in a thread so the worker's event loop stays responsive; cancellation (RUN-8) MUST take effect between albums.
- BEETS-IMPORT-12: Contract tests MUST pin, against a temp profile under `tmp_path` and generated audio fixtures: quiet import of a tagged fixture album, flexible attribute storage, `evaluate_template` on `$albumartist - $album`, and a query with `::` regex. They run first on any beets version bump.
- BEETS-IMPORT-17: The step MUST refuse (`StepRefused`) when its own `options.duplicate_action` is `remove`, `merge` or `upgrade` and the workflow is not trusted (SECURITY-10).
- BEETS-IMPORT-18: A profile's beets config that runs code MUST be loaded only when trusted. Code means `pluginpath` non-empty, or the plugins `inline` or `hook`, read as plain YAML from `config.yaml` and its `include:` files. The worker MUST load it only if the SHA-256 over those files (prefixed `rifferr beets-config v1`) is trusted for that profile in `trusted_files` (SECURITY-14); otherwise the worker MUST fail to start with a message naming the keys and `rifferr trust-config PROFILE`. The check runs before `config.load` and receives the decision through the backend factory's `config_trusted` callback (BACKEND-13).
- BEETS-IMPORT-20: The backend MUST report through `plugin_problems()` each plugin its config names that couldn't be loaded (beets only logs `** error loading plugin` and carries on). The worker MUST log each as a warning when it starts, and every `beets.import` step MUST write it to the run log as a `warning:` line, pointing to the `rifferr[plugins]` extra and `uv run --with`. Rifferr's optional extras `chroma`, `lastgenre`, `discogs` and `plugins` pass through beets' own extras for those plugins (B-067, 2026-11-20).
- BEETS-IMPORT-19: The backend MUST report through `lookup_problem()` when album lookups can't find candidates for any folder. beets: no metadata source plugin is loaded (in beets 2.x MusicBrainz is the `musicbrainz` plugin, loaded by itself only when the config has no `plugins:` list). Then the worker MUST log a warning when it starts, and every `beets.import` step MUST write a `warning:` line to the run log naming the `musicbrainz` plugin. The import still runs (B-069, 2026-11-20).
- BEETS-IMPORT-21: With `with.source_field: <name>`, every album the step imports, and every
  album an import decision of the step imports (IMPORT-UI-11), MUST get the flexible
  attribute `<name>` set to the name of the album's folder at import time: its last path
  part, the disc folders' parent for a multi-disc album. It is set inside the import, like
  the run marker, and never written to the files. A name that is a beets field MUST fail
  the import with a message; names starting with `rf_` are a validation error. Without
  `source_field` nothing is set. (Author, 2026-12-03: a "Vinyl" in the inbox folder name is
  lost once `to-staging` renames the folder.)

Note (2026-11-13, C-LANES): `beets.import` is `run_level` (LANES-6). It runs before any lane exists, and each album it imports gets a lane at the next step (LANES-1).


## Interfaces
```python
class BeetsImportParams(BaseModel):
    path: str                                    # templated
    mode: Literal["quiet"] = "quiet"             # "auto" | "interactive" in M2
    set: dict[str, str] = {}                     # extra fields, via beets import.set_fields
    options: ImporterOptions = {}                # allowlisted overrides (BEETS-IMPORT-4)
    # everything else comes from the user's beets config
```
```
backends/beets/
  __init__.py      # BeetsBackend
  config.py        # config + plugin loading (contract-tested)
  importer.py      # ImportSession subclass (quiet now; decisions in M2)
  snapshots.py     # Item/Album -> snapshot conversion
```

As implemented:
- `rifferr.backends.beets`: `BeetsBackend`, `from_profile` (entry point), `escape_template`;
  `config.py` (`load`, `overlay`, `reset` for tests, `library_paths`); `importer.py`
  (`QuietImportSession`); `snapshots.py`. Snapshot ids are `album-<id>` / `item-<id>`.
- Step: `rifferr.steps.beets_import.BeetsImportStep`; `ImporterOptions` holds the allowlist
  (`duplicate_action` also accepts beets 2.14's `upgrade`; `ask` is not offered).
- The import overlays `import.quiet: yes` and `import.threaded: no` (so stop checks and
  decisions happen one album at a time), plus `set_fields` with `rifferr_run` and `with.set`.
  `with.set` values are escaped (`$ % } ,` get a `$`) so beets keeps them literal.
- Quiet decisions: strong match → apply, otherwise `quiet_fallback`; duplicate with
  `duplicate_action: ask` → skip; resume prompts → start over.
- Skip reasons: `no strong match (quiet_fallback: skip)`, `duplicate of an album in the
  library`, `already imported (incremental)`. Duplicate reasons are the action taken
  (`skip`, `keep`, `remove`, `merge`, `upgrade`).
- "imported" decisions are reported after the import finishes; skips and duplicates as they
  happen. Run marker term: `rifferr_run::^<run id>$`.
- Without `run_id`, `import_folder` still marks albums with a fresh id so it can list them.

## Examples
```yaml
- id: import
  uses: beets.import
  with: { path: "{{ vars.inbox }}", mode: quiet }
```
Inbox with one well-tagged fixture album → step succeeds; 1 imported (has `rifferr_run`).
Skip reasons are whatever beets reports; the contract tests record them.

## Extensibility
beets plugins configured by the user load as usual and affect import and templates. The step's own options are fixed.

## Security & safety
- Uses the user's beets config read-only; Rifferr never writes to the beets config file.
- Contract tests never touch the developer's real beets config (DEV-TOOLING-6), and set `autotag: no` (or replay recorded MusicBrainz responses) so they make no network calls.
- A beets config that runs code is covered by trust (BEETS-IMPORT-18, SECURITY-14); this narrows the old boundary that left the profile's beets config outside trust.
- `beets.import` is `destructive` in the safety report when `move: true`, `write: true` or a destructive `duplicate_action` is set (SECURITY-11).

## Non-goals
- `auto` / `interactive` modes and the review queue for import decisions (F-IMPORT-UI, M2).
- `BeetsBackend.apply` (C-CHANGESET, M1).

## Open questions
- ~~Importer options per step?~~ Resolved 2026-11-11 (author): allowlisted overrides (BEETS-IMPORT-4).
- ~~`set:` in M0?~~ Resolved 2026-11-11 (author): yes, plain strings (BEETS-IMPORT-13).
- ~~Library handle?~~ Resolved 2026-11-11 (author): open per call (BEETS-IMPORT-14); S-BEETS-COMMAND may refine.
- ~~Version range?~~ Resolved 2026-11-11 (author): `>=2.14,<2.15`; bumps start with the contract tests.

Note (2026-11-13, F-IMPORT-UI): `mode` now accepts `quiet`, `auto` and `interactive`, and defaults to `auto` (IMPORT-UI-1); `duplicate_action: ask` makes duplicates import decisions outside quiet mode (IMPORT-UI-3). New params `decision_timeout` and `on_timeout` (IMPORT-UI-10); output `decisions`.
- (2026-11-18, audit SEC-08) Should the destructive `duplicate_action` gate (BEETS-IMPORT-17) also apply when the effective value comes from the user's beets config (step option unset)? Needs a backend way to read the effective importer config.
- (2026-11-18, audit SEC-08) For trusted unattended runs, should a destructive `duplicate_action` become an import decision unless the step sets an explicit opt-in? Should removed albums and paths be logged as a run event?
- (2026-11-18, audit SEC-65) Should `move` alone be trust-gated? It would need a trust confirm for every untrusted import workflow that moves files.
- (2026-11-18, audit SEC-62) Which commands count as code for BEETS-IMPORT-18: `convert`, `badfiles`, `play` and `replaygain` command backends are not counted now. The UI has no button for `trust-config` yet (API and CLI only).
- (2026-12-03) Keep the source folder name for later steps? **Answered (author, 2026-12-03):** yes, BEETS-IMPORT-21.

## Tasks
- [x] config + plugin loading module and contract tests
- [x] snapshot conversion
- [x] query/evaluate/matches via beets
- [x] quiet ImportSession + rifferr_run tagging
- [x] step type registered via entry point
- [x] contract suite run against BeetsBackend
