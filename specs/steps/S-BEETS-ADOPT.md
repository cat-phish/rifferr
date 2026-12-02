# S-BEETS-ADOPT: `beets.adopt` step
Status: Implemented
Milestone: M5

## Context
A profile's beets library starts empty, while the music folder (beets `directory`)
usually holds a collection already. Until beets knows those albums it can't flag a new
import as a duplicate, and in-place workflows (F-IN-PLACE) have nothing to work on.
Until now the docs said to run `beet import -A -C -W -q` by hand (getting-started §6).
B-094 asks for this as a feature, and the author asked for one button (2026-12-01). The
step runs in a ready workflow (`examples/workflows/adopt-library.yaml`), so the button is
that workflow's **Start run**.

"As is" means: no lookups, no tag writes, no copies, moves or renames. Only the beets
database changes. Plain `beet import -A` still runs plugins' import hooks: `lastgenre`
fetches genres into the database, `chroma` fingerprints every file, `fromfilename` fills
tags from file names. So the step leaves those plugins out. The import itself runs the
`beet` CLI as a subprocess (non-negotiable 2: the CLI can do it). Grouping folders into
albums and checking which are already in the library runs in-process, because it needs
beets' own album grouping and the library.

## Behavior
- BEETS-ADOPT-1: The step MUST accept `path` (optional, `{{ }}` interpolated) and
  `timeout` (a duration, default `1h`, per batch). Without `path` it MUST use the
  backend's first library folder (beets `directory`); with none it MUST fail and say so.
  A `path` that doesn't exist, isn't a folder or is a symbolic link MUST fail the step.
- BEETS-ADOPT-2: The backend MUST group the folder into albums the way beets' importer
  does (multi-disc folders collapse into one album), and MUST leave out every album with
  a music file that is already an item in the library. Albums with no music file are
  not counted. The step MUST log the number of albums found, already in the library and
  to adopt.
- BEETS-ADOPT-3: The remaining albums MUST be imported with beets' importer settings
  `autotag`, `copy`, `move`, `link`, `hardlink`, `reflink`, `write` and `incremental`
  off, `quiet` on and `duplicate_action: keep` (two releases with the same name are both
  kept; files already in the library never reach beets, -2), plus the run marker in
  `set_fields`. These settings MUST override the user's beets config for this import only.
- BEETS-ADOPT-4: The import MUST load the profile's plugins except those that register
  import stages or listen to import events, and except metadata-source plugins (nothing
  is looked up). The `rifferr` plugin MUST always be loaded, so Rifferr's file tags
  (C-FILE-TAGS) are read. The step MUST log the plugins it left out.
- BEETS-ADOPT-5: Albums MUST be passed to beets in batches of at most 100 folders, one
  process each, with output streamed to the step log as `beets.command` does. Cancelling
  MUST stop the running batch and start no other. A failed batch MUST fail the step after
  it; albums adopted by earlier batches stay.
- BEETS-ADOPT-6: The step's outputs MUST be `found`, `in_library` and `adopted` (albums
  carrying the run marker afterwards).
- BEETS-ADOPT-7: Files MUST NOT be created, changed, moved or deleted, except beets'
  own database and import log. Undoing the run's import (DASHBOARD-7) MUST remove the
  albums from the library only and never delete their files (DASHBOARD-18 holds: the
  files are inside the run's input folder or there is no input).
- BEETS-ADOPT-8: Running the step again on the same folder MUST adopt nothing new
  (follows from -2).

## Interfaces
```python
class BeetsAdoptParams(BaseModel):
    path: str | None = None
    timeout: Duration = "1h"

# C-BACKEND amendment: capability `adopt`
@dataclass(frozen=True)
class AdoptPlan:
    commands: list[list[str]]   # one argv per batch
    found: int                  # albums with music
    in_library: int
    left_out: list[str]         # plugins not loaded

class LibraryBackend(Protocol):
    def adopt_plan(self, path: Path, run_id: str, scratch: Path) -> AdoptPlan: ...
```
`scratch` holds files the commands need (the beets config overlay); the step removes it
afterwards.

## Examples
```yaml
name: adopt-library
description: Add the music already in the library folder to beets, as it is.
steps:
  - id: adopt
    uses: beets.adopt
```

## Extensibility
Another backend implements `adopt_plan`; the step stays the same. `path` lets a workflow
adopt a second music folder.

## Security & safety
- No user code runs; trust rules are unchanged (any workflow needs trust to run).
- Paths reach beets after `--`, so a folder name starting with `-` is never an option.

## Non-goals
- Tidying adopted albums: that's in-place-tidy (F-IN-PLACE).
- Singletons (files outside album folders are imported as beets groups them).

## Open questions

## Tasks
- [x] Capability `adopt`, `AdoptPlan`, `adopt_plan` (beets, FakeBackend)
- [x] `beets.adopt` step and entry point
- [x] Tests for BEETS-ADOPT-1 .. -8
- [x] examples/workflows/adopt-library.yaml; getting-started §6; F-IN-PLACE non-goal
- [x] Schemas and TS client regenerated
