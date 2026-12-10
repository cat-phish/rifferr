# F-WORKFLOW-EDIT: Edit workflow YAML in the browser
Status: Implemented
Milestone: M4

## Context
Architecture §6 (workflow files) and §10 (security: workflow trust). BACKLOG B-078 asks for a
workflow editor behind the Workflows hub's "Edit workflows" button. Today a workflow file can
be changed only in a text editor on the server, and then trusted with `rifferr trust` or from
the workflow page (F-UI-SHELL, SECURITY-12). The tag-script editor (TAGSCRIPT-22, API-18)
already edits a YAML file in the browser and saves it with a hash check. This spec does the
same for workflow files.

The author's decisions (2026-11-28):
- The editor is CodeMirror 6 with YAML highlighting and inline error markers.
- This spec covers raw YAML only. A GUI editor for steps (add, remove, reorder, edit `with:`)
  comes in a later spec (BACKLOG B-115).
- The AI safety review that goes with trusting is F-AI-SAFETY-REVIEW.

The editor saves the text exactly as typed. Comments, key order and quoting survive because
nothing re-serializes the YAML, so ruamel.yaml round-tripping isn't needed here (it is for
the later GUI editor).

## Behavior
- WORKFLOW-EDIT-1: `GET /api/workflows/{name}?profile=` (API) MUST stay the editor's source:
  the file text and its `sha256`. The editor MUST keep that hash and send it with the save.
- WORKFLOW-EDIT-2: `PUT /api/workflows/{name}?profile= {yaml, sha256}` MUST write the text
  as typed to the profile's workflow file, atomically (temp file and rename in the same
  folder). With `sha256`, it MUST write only if the file on disk still has that hash, and
  otherwise answer 409 `hash_mismatch` without writing.
- WORKFLOW-EDIT-3: `PUT` with `sha256: null` MUST create a new file `<name>.yaml` in the
  profile's `workflows/` folder, and MUST answer 409 `exists` if a workflow with that name
  is already there. `name` MUST match the existing workflow-name rule; a name with a path
  separator, `..` or a leading dot MUST get 400 `invalid_workflow_name` (as API-3) and
  nothing written.
- WORKFLOW-EDIT-4: The server MUST save text that doesn't validate, so work in progress isn't
  lost. The save answer MUST carry the same `valid`, `errors`, `safety`, `sha256` and
  `trusted` fields as `POST /{name}/validate`, computed from the saved text.
- WORKFLOW-EDIT-5: The server MUST NOT write a file larger than 1 MiB (413 `too_large`) or
  text that isn't UTF-8.
- WORKFLOW-EDIT-6: Saving MUST NOT grant trust. A save that changes the text changes the
  hash, so the workflow is untrusted until the user trusts the new content (SECURITY-12).
  The editor MUST say so after saving and offer the existing review-and-trust panel, with
  the static safety report for the saved hash.
- WORKFLOW-EDIT-7: A save MUST emit `workflow.saved {profile, name, sha256}` on the event
  stream. The trigger scheduler MUST reconcile after a save, so an untrusted workflow's
  triggers are disarmed at once and not at the next check (TRIGGERS-2).
- WORKFLOW-EDIT-8: `POST /api/workflows/check?profile= {name, yaml}` MUST validate text
  that isn't saved: the same errors and static safety report as `POST /{name}/validate`.
  It resolves called workflows against the profile's `workflows/` folder, and reports
  `missing_vars` as validate does. It MUST NOT write anything or read beets.
- WORKFLOW-EDIT-9: The editor MUST call the check endpoint about 400 ms after typing stops.
  It MUST cancel a check that a newer one has replaced, and show only the newest answer.
- WORKFLOW-EDIT-10: The editor MUST mark each error that has a `line` in the gutter and
  underline it at its `column`, and list every error below the editor. An error without a
  line appears only in the list. A YAML syntax error MUST still show its line.
- WORKFLOW-EDIT-11: The editor MUST show the static safety report for the text as typed,
  next to the errors, so a new `shell` step's finding appears before saving.
- WORKFLOW-EDIT-18: The validate and check results MUST carry `warnings`: likely mistakes
  that don't make the workflow invalid (a one-colon regex anchor in a query, B-106; `beets.import`
  moving or copying without the folder's other files, B-113; a `notify` step in a profile with no
  targets, B-114). The same checks as `rifferr validate`. The editor and the trust panel MUST show
  them; they never block saving, trusting or running (author, 2026-11-30).
- WORKFLOW-EDIT-12: Leaving the page, or reloading, with unsaved changes MUST ask first.
- WORKFLOW-EDIT-13: On a 409 `hash_mismatch` the editor MUST keep the user's text, say that
  the file changed on disk, and offer **Reload** (discards the edits) or **Copy my text**.
  It MUST NOT overwrite the other change.
- WORKFLOW-EDIT-14: The `/workflow-files` list MUST link each workflow to its editor at
  `/workflow-files/{name}/edit`, and MUST have a **New workflow** button. New workflow asks
  for a name and opens the editor on a short commented starter (Examples), which is not
  written until the first save.
- WORKFLOW-EDIT-15: Files outside the profile's `workflows/` folder (for example the repo's
  `examples/`) MUST NOT be writable through this API.
- WORKFLOW-EDIT-16: (Added by the author, 2026-11-30.) The workflow page `/workflows/<name>`
  (UI-REFRESH-23) MUST have an **Edit** tab after Details (`?tab=edit`) holding the same
  editor as `/workflow-files/{name}/edit`, with -8 to -13. `/workflows/~other` has no Edit
  tab. The editor route stays, and the `/workflow-files` list keeps linking to it (-14).
- WORKFLOW-EDIT-17: Switching from the Edit tab to another tab with unsaved changes MUST ask
  first, as leaving the page does (-12). Choosing to stay keeps the Edit tab and the text.

## Interfaces
```python
class WorkflowSave(_Model):
    yaml: str
    sha256: str | None  # hash the editor loaded; null creates a new file

class WorkflowCheck(_Model):
    name: str           # for messages and for resolving called workflows
    yaml: str

# PUT  /api/workflows/{name}?profile=   WorkflowSave  -> ValidateResult
# POST /api/workflows/check?profile=    WorkflowCheck -> ValidateResult (+ missing_vars)
# event workflow.saved {profile, name, sha256}
```

UI states on `/workflow-files/{name}/edit`:
- *clean*: text matches the loaded hash. The badge shows trusted or needs review.
- *dirty*: text changed. Save is enabled and leaving the page asks first.
- *checking*: a check is in flight. The old markers stay until the answer arrives.
- *conflict*: the save got 409. The Reload and Copy my text choices are shown.
- *saved, needs trust*: the review-and-trust panel (F-UI-SHELL) for the saved hash.

Frontend dependencies, all MIT: `@codemirror/state`, `@codemirror/view`,
`@codemirror/commands`, `@codemirror/language`, `@codemirror/lang-yaml`, `@codemirror/lint`.

## Examples
The starter for a new workflow:
```yaml
# A new workflow. Steps run in order for each album.
# Step types: docs/architecture.md §5 and docs/specs/steps/.
name: my-workflow
steps:
  - id: import
    uses: beets.import
```

Save conflict: the editor loaded hash `ab12…`, someone edited the file on the server, and the
save got `409 hash_mismatch`. The user's text stays in the editor.

## Extensibility
Step types from plugins validate in the editor exactly as in `rifferr validate`, because the
check endpoint uses the same registry. A later GUI editor (B-115) MUST reuse
`PUT /api/workflows/{name}` and the check endpoint.

## Security & safety
- The mutating routes keep the always-on checks: Host allowlist, Origin and JSON-only
  (SECURITY-1 to -4).
- Saving never trusts (WORKFLOW-EDIT-6). Trust stays the separate explicit action of
  SECURITY-12, now with the AI-review reminder of F-AI-SAFETY-REVIEW.
- Writing is limited to the profile's `workflows/` folder, with the path checks of
  WORKFLOW-EDIT-3 and -15 (the same rules as scripts, API-18).
- The check endpoint never runs a step, never expands templates against the library, and
  never reads secrets. Env-backed vars stay placeholders (API-16).

## Non-goals
- The GUI step editor (B-115).
- Renaming or deleting workflow files from the UI.
- Editing rules files, beets config or profile.yaml.
- Editing several files at once, or merging a conflict.
- Schema-aware autocomplete of step `with:` keys.

## Open questions
- A run that is waiting in review keeps the hash it started with. Should saving a new
  version say how many waiting runs use the old one? (Related: SEC-63 requeue re-checks
  trust.)
- Should the editor also edit called workflows in the `workflows/` subfolders, or only
  top-level files?

## Tasks
- [x] `PUT /api/workflows/{name}`: atomic write, hash check, create, name and size rules
- [x] `POST /api/workflows/check`
- [x] `workflow.saved` event and trigger reconcile
- [x] regenerate schemas and TS client
- [x] CodeMirror editor component with lint markers
- [x] editor page, dirty guard, conflict state, trust panel after save
- [x] `/workflow-files` edit links and New workflow
- [x] Playwright: edit, see an error marker, save, trust again
- [x] Edit tab on the workflow page, sharing the editor with the edit route (-16)
- [x] unsaved-changes prompt on tab switch (-17)
- [x] tests: unit tests for -16, -17 (`WorkflowEditPage.test.tsx`); Playwright opens the editor from the tab
