# F-FIELD-SUGGEST: Value suggestions for text and list tag fields
Status: Implemented
Milestone: M5

## Context
Architecture §4 (tag editors) and §8 (read-only worker). The Custom field on a
`tags.choose` card has rule-value suggestions, but the same field in the Library
grid or final-write gate has to be edited from memory (B-246). The author settled
a shared source of suggestions on 2026-12-20. This extends TAG-GRID-5,
TAGS-CHOOSE-4, CHOICE-GROUPS-4 and REVIEW-14, and supplies inputs for F-ALBUM-EDIT.

Approved by the author on 2026-12-20.

## Behavior
- FIELD-SUGGEST-1: For a text or list field, suggestions MUST begin with the labels
  of every choice rules file under the current profile's `rules/` folder whose
  `target` names that field. Process files by file name, keeping rule order inside
  each. Include labels without a `when`. Deduplicate values, keeping the first
  occurrence. A workflow need not reference the file. Other rules-folder files without
  a choice rules target do not contribute labels. Skip a rules file that fails to load
  and log the failure once without blocking the editor.
- FIELD-SUGGEST-2: The profile's library MUST supply distinct existing non-empty
  values for the field and scope, ordered by number of occurrences (most-used first,
  with alphabetical ties). A list contributes its individual entries, not a joined
  string. Read only the library belonging to the requested profile. An uninitialized
  DB answers with an empty list (LIBRARY-HUB-1).
- FIELD-SUGGEST-3: The library-values endpoint MUST filter by what the person typed
  (`q`, matched case-insensitively within a value), return at most `limit` distinct
  matching library values (default and maximum 20), and answer through the profile's read-only
  worker (WORKER-11), including during an import. The value lookup goes through the
  LibraryBackend protocol. It performs no tag writes or cover reads.
- FIELD-SUGGEST-4: While typing, the editor MUST show matching rule labels first (-1),
  then library values (-2, -3), without duplicates. Use the current profile, field,
  scope and typed query so a late answer for an earlier query or another field never
  replaces the current list. When neither source supplies matching suggestions, the
  input remains usable without a dropdown. Numbers and dates get no suggestions.
- FIELD-SUGGEST-5: The same text/list suggestion behavior MUST be used by the
  Library grid cell editor, the editable review gate grid (e.g. final-write), each
  text/list field of the Edit… form (F-ALBUM-EDIT), and Custom fields on individual
  and grouped `tags.choose` cards. Existing Custom initial values and learning
  behavior (TAGS-CHOOSE-4, -10) still apply.
- FIELD-SUGGEST-6: Choosing a suggestion MUST behave exactly like typing that value.
  Any free-text value remains allowed, including values absent from both sources,
  with normal field-type checking and no rule-vocabulary warning. Merely viewing
  suggestions never edits a tag or learns a rule.

## Interfaces
- `GET /api/profiles/{profile}/library/values?field=genres&scope=album&q=pu&limit=20`
  returns `{rule_values: list[str], values: list[str]}`. The scope is `album` or
  `item`. The server loads and filters matching rule labels in file order using the
  S-TAGS-CHOOSE loader. The read-only backend returns the ranked library values,
  bounded by `limit`.
- The UI uses a shared field input wherever -5 applies, respecting the field kind
  advertised by the backend.

## Examples
For a list field `genres`, suppose the profile's rules contain labels Punk, Ska,
and the library's most used values are Ska, Punk, Rock. With an empty search the
suggestions are Punk, Ska, Rock. Typing "pu" offers Punk. The person can still enter
a new label. The same field in another profile uses that profile's rules and its own
library.

## Extensibility
Any field may gain rule suggestions by adding a choice rules file with that target.
Library value reading belongs to the backend, so every backend can provide the same
editor behavior.

## Security & safety
The endpoint is authenticated like other library reads. Field names and query text
must be handled as values, not executable queries or SQL. Rules are loaded only from
the selected profile's rules folder. Render suggestions as text (TAG-GRID-14).
The endpoint and all suggestion lookups are read-only.

## Non-goals
- Vocabulary enforcement.
- Suggestions in Delete field… (which chooses field names).
- Per-field ranking configuration or AI-generated suggestions.

## Open questions
None from the 2026-12-20 grill.

## Tasks
- [x] Rule label discovery and ordering, including invalid and unused files
      (FIELD-SUGGEST-1).
- [x] Backend, read-only worker and bounded API lookup with tests for scope, counts,
      list entries, filtering, empty DB, and profile isolation (FIELD-SUGGEST-2, -3).
- [x] Shared input for both grids and individual and grouped Custom choices
      (FIELD-SUGGEST-4 .. -6), with frontend tests and Playwright coverage of a
      grid edit and a Custom choice.
- [x] Use the shared input in the Edit… form (F-ALBUM-EDIT, FIELD-SUGGEST-5, -6).
- [x] Regenerate API types and sync F-TAG-GRID, S-TAGS-CHOOSE, F-CHOICE-GROUPS and
      the edit-enabled review gate description in S-REVIEW.
