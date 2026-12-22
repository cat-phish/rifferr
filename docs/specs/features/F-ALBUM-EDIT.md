# F-ALBUM-EDIT: Edit several album or track fields together
Status: Implemented
Milestone: M5

## Context
Architecture §4 (tag editing) and §8 (backend). The Library Browse tab's Set field…
action handles one field at a time (TAG-GRID-6). An artist rename involving both
`albumartist` and `albumartist_sort` takes two runs, reviews and moves when using
Move files to match (F-LIBRARY-HUB). The author settled the multi-field form on
2026-12-20 (B-258).

This spec amends TAG-GRID-6 and LIBRARY-HUB-12, -15, -19, -20 and -21. It uses the
shared field suggestions of F-FIELD-SUGGEST.

Approved by the author on 2026-12-20.

## Behavior
- ALBUM-EDIT-1: Library Browse MUST replace Set field… with Edit… for the selected
  rows. The dialog MUST offer a remembered field-list switch ("Grid columns" for the
  visible grid columns, "All fields with a value" for every field set on any selected
  row). The switch position is stored in browser localStorage. Both views include
  Add field for any field, including flexible attributes. Album scope shows album
  fields and track scope shows item fields. Delete field… stays available as today.
- ALBUM-EDIT-2: For ticked rows, each input MUST start with the value shared by all
  selected rows, pending edits included. When values differ, start empty with
  "(several values)" as the placeholder. A shared list starts with its entries
  individually. For "Select all N matching", the all-fields list MUST cover the
  matching selection; inputs start empty with "(not loaded)", as LIBRARY-HUB-15.
  Each row uses the same input as the grid cell (list input for list fields, text
  input otherwise), with F-FIELD-SUGGEST suggestions.
- ALBUM-EDIT-3: Only fields whose values the person changes MUST be submitted, whether
  prefilled, mixed or not loaded. Switching the field-list view must preserve edits
  made in the dialog, including added fields. A per-field Remove field action makes
  that field a deletion; clearing the text input sets empty text. Submitting a form
  with no changed fields creates no edit or run. A row may carry either a set or a
  deletion.
- ALBUM-EDIT-4: `POST /api/profiles/{profile}/library/bulk-edit` MUST accept `set`
  and `delete` in one request, with at least one changed field in total and at most
  50 across both. A field in both is a validation error (422), and the existing
  single-operation requests stay valid. Generate one `tags.script` step containing
  the equivalent set and delete actions, with `apply: review`. Preserve literal
  values (including individual list entries), protected-field checks, selection
  rules and review grouping of LIBRARY-HUB-15, -16, -20. Only the selected tracks
  of a track-scope query may be edited.
- ALBUM-EDIT-5: With only ticked rows and the move checkbox unticked, Edit… MUST
  add the edited fields and deletions to those rows' pending grid edits. Apply saves
  them together through TAG-GRID-7 .. -11 (one request, existing per-album ChangeSets
  and undo). "Select all N matching", or ticking Move files to match, MUST submit
  one bulk-edit run for every edited field (ALBUM-EDIT-4). No run per field.
- ALBUM-EDIT-6: The dialog MUST keep the Move files to match checkbox and its
  availability, hint and disabled states (LIBRARY-HUB-19, -20), including the existing
  restriction to album selections or all matching tracks for moves. While checked,
  the confirm button reads "Edit and move". The run uses the current `ui.move_with`
  rules exactly as LIBRARY-HUB-21 .. -22 do. Each accepted album has one tag review
  for the combined fields and then one move; the review's move notice and undo stay.

## Interfaces
```json
{
  "album_ids": ["412", "977"],
  "scope": "album",
  "move": true,
  "set": {"albumartist": "Culture Shock (2)", "albumartist_sort": "Culture Shock (2)"},
  "delete": ["comment"]
}
```

`LibraryBulkEditBody` keeps its existing optional `set` map and `delete` list
with combined validation. Existing query or album-id selection and response (202
with run id) stay. Use the backend field names and kinds to populate the form,
using a read-only lookup of the matching selection's field names if the loaded
page cannot describe all selected rows. No new manual apply endpoint is needed.

## Examples
Two selected albums have different comments but share the album artist Culture
Shock. The user changes album artist and album artist sort, and removes comment.
With Move files to match enabled both changed fields and the removal are reviewed
together. When accepted, each album moves once using its new tags.

If the user changes album artist alone and leaves the mixed comment untouched,
the request includes only the album artist. If they type an empty comment instead
of choosing Remove field, the request sets comment to empty text. Shared list
values can be edited entry by entry.

## Extensibility
Field names, types and available values come from the selected scope and backend.
Folder rules remain the profile's configured `ui.move_with` workflow step.

## Security & safety
Preserve F-SECURITY's JSON and auth checks. Field names and literal values must
pass the existing BulkEdit and manual ChangeSet validation and escaping rules,
including protection against workflow interpolation and protected-field writes.
File moves retain the directory and active-lane guards of LIBRARY-HUB-22 and
journaled undo.

## Non-goals
- A configured edit-field list per profile or special genre/artist fields.
- AI editing or validation against the suggestions vocabulary.
- Changing Delete field… or the existing move rules.

## Open questions
None from the 2026-12-20 grill.

## Tasks
- [x] Tests and backend bulk-edit validation/run generation for combined set/delete,
      literal lists and field limits (ALBUM-EDIT-4).
- [x] Multi-field form, shared/mixed/unloaded values, field-list switch and deletion
      behavior (ALBUM-EDIT-1 .. -3).
- [x] Connect F-FIELD-SUGGEST and existing manual/bulk edit paths, verify no-op
      fields and one run/review/move (ALBUM-EDIT-5, -6).
- [x] Regenerate API types. Playwright: edit two fields and remove one, review and
      move once, undo. Cover ticked-row manual edits and all-matching scope.
- [x] Sync amended F-LIBRARY-HUB and F-TAG-GRID behavior descriptions.
