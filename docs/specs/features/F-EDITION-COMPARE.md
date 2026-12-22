# F-EDITION-COMPARE: Tell duplicate copies apart and propose distinguishing album titles
Status: Approved
Milestone: M5

## Context
Architecture §6 (review queue), §7 (AI), §8 (backend). beets treats two albums with the same
`duplicate_keys` (default `albumartist album`) as duplicates. Since IMPORT-UI-21 an import
that hits one becomes a duplicate decision (F-IMPORT-UI IMPORT-UI-3). Two such copies are
often different releases on purpose: a deluxe or expanded edition, a vinyl rip next to a CD
rip, a reissue or remaster, or a hi-res release. Today the person has to work out the
difference and rename one copy by hand.

The author's decisions (2026-12-03):
- Detect the difference by rules automatically, by AI at the press of a button, and by AI
  automatically when a setting says so.
- The result is a **suffix on the album title** of the copy that differs, e.g.
  `Perfume and Piss (Vinyl)`, like the reference workflow's ` (EP)` suffixes
  (`examples/scripts/release-types.yaml`).
- The same comparison runs over the existing library in a workflow started by hand (S-LIBRARY-EDITIONS).

Which signals count, their labels and the suffix format are the user's (non-negotiable 1). They
live in a rules file. The engine only knows the generic condition kinds below.

## Behavior
- EDITION-COMPARE-1: `rifferr.core.editions.compare(copies, rules)` MUST be pure: no I/O,
  no backend, no network. It takes one `EditionFacts` per copy (the first is the subject, e.g.
  the new import) and returns an `EditionVerdict`. The same input MUST give the same verdict.
- EDITION-COMPARE-2: A rules file (`editions.rules`, YAML, relative to the profile directory)
  MUST define a list of `signals`, each with `name`, `label`, `priority` (default 0) and a
  `when` condition. Condition kinds:
  - `folder: <regex>`, matched against the copy's folder name;
  - `files: <regex>`, matched against the names of the files in its folder;
  - `log: <regex>`, matched against the text read from its log files (EDITION-COMPARE-4);
  - `field: {<name>: <regex>}`, matched against an album field, or for an item field the
    most common value over the items;
  - `higher: <field>`, the copy's numeric value (max over items for item fields) is above
    every other copy's;
  - `more_tracks: <n>`, the copy has at least n tracks more than every other copy;
  - `differs: <field>`, the copy's value is not shared by any other copy;
  - `any: [...]` and `all: [...]` to combine conditions.
  An unknown condition kind, a bad regex or a duplicate signal name MUST be a load error naming
  the file and the signal. Regexes are Python `re`, matched with `search`.
- EDITION-COMPARE-2a: A condition `fact: <name>` MUST fire when the folder fact `<name>`
  (C-FOLDER-FACTS, the beets config's `rifferr.folder_facts`) counts 1 or more in the copy's
  folder, counted the same way for a folder not yet imported. The evidence is
  `<name>: <count>`. A `fact:` naming a folder fact the beets config doesn't define MUST be
  a rules error naming the fact (EDITION-COMPARE-6). This keeps one word list for the vinyl
  review and the comparison (author, 2026-12-03).
- EDITION-COMPARE-3: A signal *distinguishes* a copy when it fires for that copy and for no
  other copy in the comparison. Each copy's suggested label MUST be the label of its
  highest-priority distinguishing signal. If two signals tie on priority, the earlier one in
  the file wins. Its suggested suffix MUST be the rules' `suffix` format (default
  `" ({label})"`) with `{label}` replaced. A copy with no distinguishing signal gets no suffix.
  Signals that fire on every copy are listed as shared, not as distinguishing.
- EDITION-COMPARE-4: The worker MUST gather `EditionFacts` read-only, from:
  - the album fields (the candidate's fields for a copy not yet imported) and the items;
  - the copy's folder: file names, and the text of files matching the rules' `logs` globs
    (default `["*.log", "*.txt", "*.nfo"]`).
  It MUST read at most 20 such files and at most 64 KiB of each. It MUST stay inside the
  album's folder (no symlinks out) and MUST decode the text as folder facts do
  (UTF-16 with a BOM, else UTF-8, else Latin-1; FOLDER-FACTS-3), since rip notes are
  often UTF-16. A copy whose
  folder is missing gets facts from the library only, and the verdict notes "folder not found".
- EDITION-COMPARE-5: `EditionVerdict.sure` MUST be true only when every copy's resulting
  title (album + suggested suffix) differs from every other copy's, and no copy has two
  distinguishing signals tied at its top priority. Otherwise it is false, with a reason.
- EDITION-COMPARE-6: A duplicate import decision (IMPORT-UI-3, -21) MUST carry the rules
  verdict in `ImportDecision.edition` when it is created, comparing the new copy (subject)
  with the albums in `duplicates`. If the profile sets no `editions.rules`, `edition` stays
  null and the card shows no Edition panel. A rules load error MUST become the verdict's
  `error`, never a failed decision.
- EDITION-COMPARE-7: `POST /api/imports/{id}/edition {source: "rules" | "ai"}` MUST start a
  job that recomputes the rules verdict, or adds an AI verdict next to it (the rules verdict
  is kept), and stores it on the pending decision. It is a mutating JSON endpoint under the
  usual Host/Origin checks (F-SECURITY). On a decision that isn't a pending duplicate, it
  MUST return 409.
- EDITION-COMPARE-8: The AI task `edition.compare` MUST receive the copies' facts (log text
  cut to 4 KiB per file), the rules' labels and the optional guidance file. It MUST return
  per copy a `label` (string or null), `confidence` 0..1 and a `reason` of at most 300
  characters. The answer is schema-validated. Labels are matched to the rules' labels with
  the profile's lookalikes (AI-CORE-13); a new label is allowed. The suffix is always built
  from the rules' `suffix` format, never taken from the model.
- EDITION-COMPARE-9: The AI runs automatically according to the first of these that is set:
  the Settings page override (F-SETTINGS), then the profile's `ai.editions.mode` (default
  `off`). `off` means only the button runs it. `unsure` runs it when a duplicate decision is
  created and the rules verdict has `sure: false`. `always` runs it for every duplicate
  decision. Like AI-SUGGEST-8, an automatic run MUST NOT hold the lane longer than
  `ai.timeout` plus retries. A failure leaves a note on the card, never fails the lane. With
  no AI configured, automatic runs are off and the Ask AI button is hidden.
- EDITION-COMPARE-10: The duplicate card MUST show an Edition panel with (amended
  2026-12-22: the Edition review card of F-EDITION-RENAMES reuses the same panel):
  - per copy (the new folder and each existing album), the distinguishing and shared
    signals, with their evidence (the matched text, field values or file name);
  - the AI answer when there is one (label, confidence, reason);
  - an editable title suffix per copy, the old albums included, prefilled with the AI
    label's suffix if the AI was asked, otherwise the rules' suggested suffix. Filling one
    in only proposes the rename (EDITION-COMPARE-11);
  - **Compare again** and **Ask AI** buttons (EDITION-COMPARE-7).
- EDITION-COMPARE-11: The decision body for `keep` MUST accept
  `suffixes: {<copy>: <suffix>}`, where the copy is `new` or an existing album id from
  `duplicates`. After the import succeeds, the worker MUST propose one album-title ChangeSet
  per non-empty suffix (the new album and any old album alike), setting `album` to the
  current album value plus the suffix. They MUST be held for review in the run's review
  queue (`proposed`), never applied by the Keep both press (author, 2026-12-03), and apply
  through the engine and the journal once accepted (non-negotiable 3). A ChangeSet whose
  suffix came from the AI MUST carry its `ai_input`. A suffix the album already ends with
  MUST NOT be proposed again (idempotent). The suffixes go only with `keep`: `skip`,
  `remove` and `merge` MUST reject them as a bad request (400, as the API answers every
  invalid decision body). (Amended 2026-12-22: when the run's stored workflow has a
  `library.editions` step with `scope: run` after the import step, Keep both instead saves
  the suffixes the person changed with the imported album, an emptied one included, and proposes no ChangeSets.
  They fill that album's Edition review; see EDITION-RENAMES-4.)
- EDITION-COMPARE-12: Renaming an existing album changes its tags only. Its folder moves when
  a workflow's `library.move` step runs or by the Library hub's move action, as for any tag
  change.

## Interfaces
```python
class EditionFacts(BaseModel):          # rifferr.core.editions
    copy: str                           # "new" or an album id
    label: str                          # "GBH - Perfume and Piss [FLAC]" for people
    folder: str | None                  # folder name only
    fields: dict[str, FieldValue]       # album fields
    items: list[dict[str, FieldValue]]  # item fields (format, bitdepth, samplerate, length, …)
    files: list[str]                    # file names in the folder
    logs: dict[str, str]                # file name -> text (bounded, EDITION-COMPARE-4)
    notes: list[str] = []               # e.g. "folder not found"

class SignalHit(BaseModel):
    signal: str; label: str; priority: int; evidence: str

class CopyVerdict(BaseModel):
    copy: str
    distinguishing: list[SignalHit]
    shared: list[SignalHit]
    label: str | None                   # the suggested label (EDITION-COMPARE-3)
    suffix: str | None

class EditionAI(BaseModel):
    copy: str; label: str | None; suffix: str | None; confidence: float; reason: str

class EditionVerdict(BaseModel):
    copies: list[CopyVerdict]
    sure: bool
    reason: str | None = None
    ai: list[EditionAI] | None = None
    ai_error: str | None = None
    error: str | None = None            # rules load error

# ImportDecision gains: edition: EditionVerdict | None = None   (additive)
```
```yaml
# profile.yaml
editions:
  rules: rules/editions.yaml
ai:
  editions: { mode: off }               # off | unsure | always (EDITION-COMPARE-9)
```
```yaml
# rules/editions.yaml (shape; the full example is examples/rules/editions.yaml)
suffix: " ({label})"
logs: ["*.log", "*.txt", "*.nfo"]
guidance: editions-guidance.md          # optional, for the AI
signals:
  # The vinyl suffix as the author names it (C-FOLDER-FACTS, 2026-12-03). 24-bit is never
  # a title suffix: it belongs in folder names only (B-046).
  - name: vinyl
    label: Vinyl
    priority: 30
    when:
      any:
        - fact: vinyl_txt        # folder facts in the beets config (EDITION-COMPARE-2a)
        - fact: vinyl_log
        - fact: vinyl_nfo
        - folder: '(?i)\bvinyl\b'
  - name: deluxe
    label: Deluxe Edition
    priority: 20
    when:
      any:
        - folder: '(?i)\b(deluxe|expanded|anniversary)\b'
        - field: { albumdisambig: '(?i)deluxe|expanded|anniversary' }
        - more_tracks: 3
  - name: remaster
    label: Remaster
    priority: 10
    when:
      any:
        - folder: '(?i)remaster'
        - field: { albumdisambig: '(?i)remaster' }
```
API:
- `POST /api/imports/{id}/edition {source}` → `{job_id}` (EDITION-COMPARE-7).
- `POST /api/imports/{id}/decision` body gains `suffixes?: {string: string}`
  (EDITION-COMPARE-11).

UI states of the Edition panel: no rules (hidden), rules error (red note), verdict sure
(green "Copies can be told apart"), verdict unsure (yellow, with the reason), AI running, AI
answer, AI failed (note).

## Examples
New folder `GBH - Perfume And Piss (2010) [Vinyl 24-96]` with `lineage.txt` naming the
cartridge and phono preamp, bitdepth 24. Existing album 3414, MP3, no notes:
- the new copy's distinguishing signal is `vinyl` (log: "cartridge"; folder: "Vinyl"), so
  its label is `Vinyl` and its suffix ` (Vinyl)`. Its 24 bits show only in the folder name,
  through the path format;
- album 3414 has no distinguishing signal, so no suffix;
- `sure: true`. Keep both with that suffix imports, then proposes renaming the new album to
  `Perfume and Piss (Vinyl)`. The rename waits in the review queue.

Two identical FLAC rips with no logs: no signal distinguishes, so `sure: false` with reason
"no signal tells the copies apart". With `ai.editions.mode: unsure` the AI is asked
automatically.

## Extensibility
- Signals, labels, priorities, suffix format, log globs and guidance are all in the rules file.
- Condition kinds are fixed in this spec. A new kind is a spec change.
- The AI task is an ordinary `rifferr.ai_tasks` entry point (non-negotiable 7).

## Security & safety
- Facts gathering is read-only and bounded (EDITION-COMPARE-4); it never follows symlinks
  out of the album folder.
- Log text and folder names are untrusted data. The AI prompt marks them as data, not
  instructions. The answer is schema-validated, and only a label is taken from it.
- Sending facts to an AI provider sends folder names and log excerpts. With mode `off`
  nothing is sent unless the person presses Ask AI.
- Renames are journaled ChangeSets and can be undone (C-JOURNAL).

## Non-goals
- Deciding which copy to keep, or deleting either one.
- Audio analysis (spectral checks for transcodes, real dynamic range).
- Renaming folders directly. Folders follow tags through `library.move`.

## Open questions
1. ~~Apply suffixes on Keep both, or hold them for review?~~ **Answered (author,
   2026-12-03):** held in the review queue (EDITION-COMPARE-11).
2. ~~Default for `ai.editions.mode`?~~ **Answered (author, 2026-12-03):** `off`.
3. ~~Offer the old album a suffix?~~ **Answered (author, 2026-12-03):** yes, prefilled when
   it is the copy that differs, and only proposed, for review (EDITION-COMPARE-11).
4. ~~Reuse folder facts?~~ **Answered (author, 2026-12-03):** yes, through the `fact:`
   condition (EDITION-COMPARE-2a); `log:` stays for words no folder fact covers.
   Was: C-FOLDER-FACTS (Draft) already plans reading rip logs into `rf_<name>` album facts for
   vinyl (B-045). Should this spec reuse those facts (conditions `field: {rf_vinyl_log: …}`)
   instead of its own `files` and `log` condition kinds, so there is one file reader? That
   needs C-FOLDER-FACTS approved first, plus a way to compute folder facts for a folder that
   isn't imported yet.
   **Implementation note (2026-12-03):** the condition kinds stay as specified, so a folder
   not yet imported can be compared; the worker reuses the folder-facts file reader
   (`backends/localfs.py`), so there is still one bounded reader. Reply here to change it.
5. `differs` compares one copy with all the others, so with exactly two copies it fires on
   both and lands under *shared*. It only distinguishes among three or more copies. Is that
   what you want, or should a two-copy `differs` count for the subject (the new import)?

## Tasks
- [x] `core/editions.py`: models, rules loader, `compare`; tests per behavior and a
      Hypothesis property (EDITION-COMPARE-1: same input, same verdict; suffix not added
      twice).
- [x] Worker facts gathering (bounded, read-only) and verdict on duplicate decisions.
- [x] `edition.compare` AI task and the automatic mode.
- [x] API route, decision `suffixes`, post-keep ChangeSets.
- [x] Edition panel in `ImportDecisionView.tsx`; vitest.
- [ ] Playwright test for the Edition panel.
- [ ] Settings page control for `ai.editions.mode` (EDITION-COMPARE-9); profile.yaml works now.
- [x] `examples/rules/editions.yaml`, `examples/rules/editions-guidance.md`; regenerate
      the schemas and the TS client.
