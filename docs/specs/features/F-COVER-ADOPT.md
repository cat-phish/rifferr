# F-COVER-ADOPT: Safe local cover adoption and cover file extensions
Status: Approved
Milestone: M5

## Context
Architecture §6 (cover search) and §8 (library backend). During unattended imports,
`covers.search` has adopted back covers, disc scans and small thumbnails as album art
(B-247, B-248, B-110). Restricting the local provider's patterns prevents those mistakes
but also hides images that a person could choose in the picker (B-255).

The author settled the following changes on 2026-12-20. They amend COVERS-SEARCH-12,
-13, -16, -17, COVERS-RESIZE-7 and the cover-setting and picker interfaces in C-PROFILE,
F-SETTINGS and F-COVER-PICKER.

Approved by the author on 2026-12-20.

## Behavior
- COVER-ADOPT-1: `covers.search` MUST accept `with.adopt_names`, an ordered list of
  case-insensitive file-name globs (default `["cover.*", "folder.*"]`), with no
  directory components. Only a file directly in the album's folder whose name matches
  a glob is eligible for automatic adoption. A lone image with another name is ineligible. Among eligible images that
  pass -2, choose the first by glob order, then alphabetically by file name. An empty
  list allows no automatic adoption.
- COVER-ADOPT-2: To be adoptable, an image MUST be readable and pass the same image
  validity, real-size and shape checks as an automatically chosen online cover
  (COVERS-SEARCH-9, -13), including `covers.min_size` and
  `covers.max_aspect_error`. If the first named candidate fails, try the next eligible
  one. Local provider `patterns` MUST continue to control only the candidates listed
  in searches and the picker, independently of `adopt_names`.
- COVER-ADOPT-3: With `only_missing: true`, an existing valid artpath still skips the
  step. With `local_counts: true` and the local provider enabled, only an adoptable
  image (-1, -2) counts as existing local art. If `adopt_local: true`, that image
  becomes art via a ChangeSet (COVERS-SEARCH-15); if false, the album skips as before.
  With `local_counts: false`, a folder image never causes this skip or early adoption.
- COVER-ADOPT-4: When no usable art counts, the step MUST proceed to its normal search.
  With `choose: auto`, automatic selection of a local candidate MUST also satisfy
  -1 and -2, so falling through cannot silently select a back cover or thumbnail.
  Online candidates retain the normal ranking, score and retry rules. When no candidate
  qualifies, `on_none: review|skip|fail` applies. With `choose: review`, the normal
  cover review opens. Local images rejected by the adoption name rule remain ordinary
  picker candidates if they match the provider's patterns. Those failing the size or
  shape filters MUST remain available under Show hidden with the existing
  `too_small`/`aspect` reason (COVER-PICKER-8). A person can still pick such an image
  (COVERS-SEARCH-21).
- COVER-ADOPT-5: `profile.yaml` MUST accept `covers.extensions`, a map from source file
  extension to desired extension, with default `{}` (keep the extension). Keys and
  values are safe extension strings without a leading dot or path separators, matched
  case-insensitively. The backend MUST apply the mapping whenever Rifferr sets a cover,
  including local adoption, automatic download, a cover review decision, the library
  picker (including uploads) and `covers.resize`. The mapping changes the file name,
  keeping the backend's art basename (beets' `art_filename`) and the image bytes and
  format chosen by the existing cover operation. Existing profile settings reads and
  round-trip writes MUST preserve this map.
- COVER-ADOPT-6: The chosen image MUST end up at the resulting cover name when that name
  is already taken by a different file. The backend MUST move the other file aside to
  the cover basename plus `-original` and its existing extension (numbered when taken,
  following the existing free-name rule). An adopted local image is renamed from its
  original name. The existing byte-identical-copy rule for resize (COVERS-SEARCH-16)
  still applies. A different file is never overwritten or deleted. The journal MUST
  record the original and displaced names before changing them, and undo MUST restore
  both names and the previous art state. A later conflicting file change refuses undo
  as in COVERS-SEARCH-17 and C-JOURNAL.
- COVER-ADOPT-7: The main example profile MUST remove its local provider patterns override
  so every default folder image is offered in the picker. The main and listen example
  profiles MUST set `covers.extensions: {jpeg: jpg}`. The main workflow's art step
  keeps `local_counts: false`; the listen workflow uses the new adoption defaults
  without a step edit.

## Interfaces
```yaml
# workflow
- id: art
  uses: covers.search
  with:
    adopt_names: ["cover.*", "folder.*", "front.*"]
```

```yaml
# profile.yaml
covers:
  extensions: {jpeg: jpg}
```

The step's default list has only the first two patterns. Expose the new step parameter
and profile setting through their generated schemas and preserve the existing review
and cover-picker decision APIs.

## Examples
With default adoption names, a minimum short side of 500 px, aspect tolerance 0.1,
and no existing art:

| Folder contents | Expected automatic adoption |
|---|---|
| `back.jpg` (1000×1000) | None. Ordinary search and review rules apply. |
| `cover.jpg` (128×128) | None. The image is marked too small in review. |
| `cover.jpg` (1270×1000) | None. The image is marked wrong shape in review. |
| `back.jpg`, `Cover.JPEG` (1000×1000 each) | Adopt `Cover.JPEG`. |
| `cover.jpg`, `folder.jpg` (1000×1000 each) | Adopt `cover.jpg`. |

With `{jpeg: jpg}`, a valid `Cover.JPEG` becomes `cover.jpg`. If a too-small
`cover.jpg` is present and `folder.jpeg` is adopted, the latter becomes `cover.jpg`
and the small image becomes `cover-original.jpg`. Undo restores `folder.jpeg` and
the small image's `cover.jpg` name.

## Extensibility
The workflow defines acceptable adoption names. The profile defines filters, provider
patterns and extension mappings. Cover writes and their undo use the backend's existing
art capability.

## Security & safety
Only images within the album folder may be adopted or served as local candidates.
Existing cover byte limits, content checks, ChangeSet conflict checks and journal-first
writes apply to every source. Globs and extensions cannot address another directory.

## Non-goals
- Image-content detection of front covers.
- Renaming other images, including scans in an Art subfolder.
- Changing the meaning of `local_counts: false` or the existing manual override of
  cover filters.

## Open questions
None from the 2026-12-20 grill.

## Tasks
- [ ] Tests and step changes for name ordering, real filters, skip and fall-through behavior
      (COVER-ADOPT-1 .. -4), including a local-only search and a filtered review candidate.
- [ ] Profile setting and common art apply/undo paths (COVER-ADOPT-5, -6), including
      collisions, numbered backups, undo and every source of cover writes.
- [ ] Update the reference profiles (COVER-ADOPT-7), validate main/listen workflows,
      regenerate schemas and API types.
- [ ] Playwright: filtered local candidate still selectable in the picker.
- [ ] Sync amended behavior descriptions in S-COVERS-SEARCH, S-COVERS-RESIZE,
      C-PROFILE, F-SETTINGS and F-COVER-PICKER.
