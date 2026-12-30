# Testing checklist

What is on `testing` and still needs trying on the test server before it goes to `main`.

## Rules

- **On each push of `testing`:** add a section at the bottom, headed with the date and the
  `dev` commit range. Add one `- [ ]` item per user-visible change, written as what to try
  (where to go, what to do, what should happen). Backend-only or docs-only changes need no
  item. A push with no app code (only tests, test config, docs, hooks, scripts) needs no
  section; `.githooks/pre-push` lets it through.
- Each item ends with its commit and date: `(<sha>, YYYY-MM-DD)`, or
  `(<first>..<last>, YYYY-MM-DD)` when it took several commits. The date is the last
  commit's. List items oldest first, by their first commit.
- **While testing:** tick an item (`- [x]`) once it works. If it does not, leave it unticked
  with a note under it. The fix's own push adds a "retest" item.
- **Merging into `main`:** `testing` is one straight line, so `main` can take it up to any
  commit. Find the oldest unticked item. The merge point is the commit just before its first
  commit. If that point falls inside a ticked item's range, move it back to just before that
  item's first commit, so no feature is half merged. Branch there
  (`git branch release <sha>`), push it, and open the PR to `main` from it. After the merge,
  tag the merge commit with the date (`git tag -a 2026.12.01 <merge sha> -m "..."`, with a
  `.2` suffix for a second tag that day) and push the tag. Then delete the items it carried,
  and any empty section. Git history keeps them. Never cherry-pick features out of the middle.

## 2026-12-09 — dev bf8fe95..85f09d5

- [ ] Choice groups: open a group card that has an album with a `group_when` rule. That album should stay out of the group card and show on its own. (bf8fe95, 2026-12-04)
- [ ] Send back: open a send-back dialog while a job is still running. It should list the stopped jobs and offer "Send back anyway". The label should say changed files may hold outside edits. (b90c41c..6ca821a, 2026-12-05)
- [ ] Artist variants: open a grouped card with a library rename. It should show a rename warning. Waiting choice cards should update live. (d672a69..154e9cb, 2026-12-05)
- [ ] Library move, collabs: import an album with a collab artist. Its folder should sit under an `ᐧ`-prefixed folder in the library. (310c950, 2026-12-05)
- [ ] Library move, destination trees: open an album's destination. It should show a per-album tree and a combined tree. Cycling the level should change the depth. (6f82ce8, 2026-12-05)
- [ ] Release suffixes: an album with a bracketed or parenthesized Live, EP or Single suffix should tag the same as one without it. (5e75f32, 2026-12-05)
- [ ] AI suggestions: run a `tags.choose` step on several albums. Up to `ai.concurrency` suggestions should run at once. Reviews should still open in album order. (9664d62, 2026-12-06)
- [ ] Security: an AI provider address that writes the cloud metadata IP in another form should be rejected. Promote and adopt should refuse symlinks. (5b1577b..9d7cf13, 2026-12-06)
- [ ] Review queue: review stages show 15 cards at a time. Scrolling loads the next page. (872b1ca, 2026-12-06)
- [ ] Tag grid: scroll a large library grid. It should stay smooth with no missing cards. (e099092, 2026-12-09)
- [ ] Paused runs: a run paused under an older version should show in the review queue after upgrading. (c738ca7, 2026-12-09)
- [ ] Review link: open an old `/review` link. It should land on the queue, not an error. (7c76d18, 2026-12-09)
- [ ] Retried album: retry a failed album. The run page should follow the retry and show its result. (62424c8, 2026-12-09)

<!-- Sections go below, oldest first. -->

## 2026-12-09 — dev 8d8e4fc..6f31404

- [ ] New workflow: create one. The starter comment should point to `docs/specs/steps/`. (8d8e4fc, 2026-12-09)

## 2026-12-17 — dev 0b1755e..b08c860

- [ ] Choice scope, no-change options: open a `tags.choose` card with an `actions: []` option (such as `holiday-check` in `main.yaml`). It should offer "Not a holiday album" / "Changes nothing", show "Applies to the whole album (N tracks)" on album-changing options, and only preselect a holiday when at least half the tracks match. (1b59baa, 2026-12-15)
- [ ] Choice scope, matching tracks: open a choice card with `show_tracks` enabled. It should say how many tracks match (e.g. "1 of 12 tracks match") and highlight the matched part of each track title. (d9aa1e7, 2026-12-15)
- [ ] Review audio: on a choice card, group row, review gate, or library move card, press play. It should load tracks only when played, play one card at a time, support seek / "+30 s" / next / previous, skip missing files, and transcode unsupported formats (e.g. `.wma` on iPhone) via `ffmpeg`. (d698630..20d22df, 2026-12-15)
- [ ] Batch steps: start two runs of `main.yaml` and decide both albums at `final-write`. Each album should wait at `replaygain`, and its run should show `waiting_batch` with no notification. (4e956f4, 2026-12-16)
- [ ] Batch steps: on the Pipeline tab, the `replaygain` stage should say "Waiting for batch: replaygain, 2 albums, …". While a review item waits, it should say "runs after 5m with no changes". The Review page should show the same line. (7c3af7e, 2026-12-16)
- [ ] Batch steps: press Run now. One `beet replaygain -a` call should cover both albums, each run's log should show it, and both albums should reach the `final-move` review. (63eff9b, 2026-12-16)
- [ ] Batch steps: park an album, then leave the review queue alone for 5 minutes. The batch should start on its own. With the review queue empty, it should start at once. (3318d87, 2026-12-16)

## 2026-12-17 — dev 7c8af0a..03294d5

- [ ] Choice grouping: open a `tags.choose` card from a step with no `group_by` (such as `vinyl` in `main.yaml`). It should have no "Group by albumartist" switch. Open `genre-bucket`, `holiday-check`, `artist-variants` or `artist-names`. They should have the switch, and only `genre-bucket` should start grouped. (7c8af0a, 2026-12-17)
- [ ] Search links: open a `genre-bucket` or `vinyl` card. It should show "Artist:" and "Release:" as separate rows of buttons. A group card should show only the lists that don't search one album. (7c8af0a, 2026-12-17)
- [ ] Matched fields: open a choice card with a suggested option picked by `suggest.when`. The shown fields that made it match should be highlighted and marked "matched". A suggestion picked by choice memory should highlight nothing. The shown-fields table should have row lines, and group cards should colour the fields per album. (c2cf911, 2026-12-17)
- [ ] Final-write card: run two albums to `final-write`. Each album should have its own card. Decide one while the other run is still busy. The decision should go through with no `not_waiting` error. (560f490, 38e7f38, 2026-12-17)
- [ ] Final-write card layout: the cover preview should be sharp on a high-DPI screen. Tracks should show at once, to the right of the album fields on a wide screen, with the same fields as `final-move`. "Changed by this run" should read "all 15 tracks (album field)" or "album field", not "album and all 15 tracks". (560f490, 2026-12-17)
- [ ] Cover sizes: run a cover search on an album. Candidates from Cover Art Archive, iTunes or Discogs should show a size such as `600×600` instead of "size unknown" once the search finishes. A `min_size` filter should then drop small ones. (d837808, 2026-12-17)

## 2026-12-18 — dev 67569f3..06692e2

- [ ] Search by ID: on an import decision, paste `https://www.discogs.com/release/29389726-Various-Oi-Aint-Dead-Volume-8-Chaos-In-Nederland`. "→ Discogs 29389726" should show under the box. A MusicBrainz release URL should show "→ MusicBrainz <MBID>". A bare number should show nothing. (b3082ab, 2026-12-18)
- [ ] Lookup message: press Search by ID. "Looking it up …" should show, then change to "Lookup finished: found 1 release." once the lookup job ends, without reloading the page. (06692e2, 2026-12-18)

## 2026-12-18 — dev 035f779..76f2a80

- [ ] Run order: with albums queued at `import` and imported albums queued at a later step (for example `to-staging`), the oldest run should go next, so imported albums keep moving to the library while new ones wait their turn. (76f2a80, 2026-12-18)

## 2026-12-18 — dev b387208..f4a0d87

- [ ] `%aunique` paths: keep both copies of an album with the same album artist and name (for example a standard and a deluxe edition). At `to-staging` and `final-move`, the copies should get different folders, such as `(2000) O Brother, Where Art Thou_ (deluxe edition) [FLAC]` next to `(2000) O Brother, Where Art Thou_ [FLAC]`, instead of a move conflict. (f4a0d87, 2026-12-18)

## 2026-12-18 — dev a6586fc..7cc8325

- [ ] Search links: open an `artist-variants` card and an `album-kind` card. Each should show "Artist:" and "Release:" rows of search buttons. On a grouped `artist-variants` card, at least the artist row should show. (7cc8325, 2026-12-18)

## 2026-12-18 — dev 306365b..9dd1615

- [ ] Set field prefill (B-226): in the Library hub, select two or more albums that share the same value for a field (including pending edits) and choose **Set field…**. The Value box should start with that shared value. Select rows with different values: the box should stay empty with "(several values)". Select a list field with several entries: it should show "(several list entries)". (306365b, 2026-12-18)
- [ ] Album search name and Settings (B-237): open Settings → Search links. The new "Album search name" card should show patterns read from workflow and script actions (and any that can't be used). Add a custom regex under `search.album_strip`, save, and open a choice card for a matching album: Release search links should use the stripped name while the album tag keeps its original text. (81fab4c, 2026-12-18)
- [ ] Cover search name (B-237): add `search.album_strip: [' \(Vinyl\)$']` to `profile.yaml` (or use a workflow action that adds " (Vinyl)"). Run `covers.search` on an album tagged "Abbey Road (Vinyl)". The run log and the cover review's Album box should show "Abbey Road", and the album tag should keep " (Vinyl)". In the library, "Change cover" should also start with "Abbey Road", and the picker's search links should use it. A cover review already waiting before the change should open with the search name and its stored covers. (9dd1615, 2026-12-18)

## 2026-12-19 — dev 31e26d7..73f6936

- [ ] Choice year: open a `genre-bucket` card for an album with `original_year` 1979 and `year` 2020. The album name should read "Album (1979)". An album without `original_year` should show its `year`, and one with neither no year. Turn on grouping: each album row should show the same. Release search links should still use 2020. (31e26d7, 2026-12-19)
- [ ] Custom fields: on a single `album-kind` card pick Custom. `albumartists` should start empty and `albumartist` with its current value. Change only `albumartist` and apply: the album's `albumartists` must stay as it was. On a grouped `genre-bucket` card, Custom should start with every field empty, and applying with only one field edited must not clear the others. (31e26d7, 2026-12-19)
- [ ] Genre fallback buckets: copy the updated example `rules/genres.yaml` (it sets `fallback.only_labels: true`) into the profile. Open a `genre-bucket` card for an album with a sub-genre no rule matches, whose top-level genre is not one of your buckets. That genre should not be offered; Custom and Ask AI still should be. With `learn: true`, choose a fallback bucket that is one of your buckets. A rule labelled with that bucket should appear at the end of `genres.yaml`, and the next album with the same sub-genre should get that bucket offered once (not twice). Undo the run: the learned rule should be gone. On a grouped card, choosing a fallback bucket should add one rule covering the ticked albums' unmatched sub-genres. (73f6936, 2026-12-19)

## 2026-12-19 — dev ae1bc60

- [ ] Review player in Firefox (B-230): on the Unraid server, open a review stage with several album cards in desktop Firefox. Play one card, then play a second card, then a third. On the playing card, drag the seek bar, press "+30 s" a few times, and use previous and next. It should keep playing each time, not show ⏸ with no sound. Press pause and play: it should go on from the same place. Go back to the first card and press play: it should go on where it stopped. (ae1bc60, 2026-12-19)
- [ ] Review player track list (B-228): on a choice card, a review gate and a move review, press **Tracks**. The list should open with every track in order and its length, without starting playback. Click the third track: it should play from 0:00, be highlighted, and pause any other card. On a various-artists compilation, each track's artist should show; on a normal album, only guest artists that differ from the album artist. (ae1bc60, 2026-12-19)
- [ ] Review player on an iPhone: press play on a card once. It should start the first track without saying the browser blocked playback. (ae1bc60, 2026-12-19)

## 2026-12-19 — dev 4298e16..0834509

- [ ] AI track artists (B-238): copy the updated `main.yaml` to the Unraid main profile and trust it. On a genre-bucket card for a various-artists compilation, open the AI request preview. Under "Album data" it should show `tracks.artist:` with the compilation's artists, the one on the most tracks first, and at most 20 then "and N more". Press Ask AI: the suggestions should fit the artists (for example a 2 Tone compilation gets a ska bucket). Reviews made before the update show no track artists. (4298e16, 2026-12-19)
- [ ] Review questions (B-232): copy the updated build to the Unraid main profile. On a genre-bucket card, press **Ask a question**, type "Is this second or third wave ska?" and press **Show what will be sent**: the preview should show the album data and your question. Press **Ask**: a plain-text answer appears under the question with token counts (and an estimated cost if the provider has `price_per_mtok`); the card's selected option does not change. Ask the same question again: the answer is marked cached. Reload: the answers are still there. On a group card, ask on one album row: only that row shows the answer. Skip or decide the album: its answers are gone. (792e6f6..0834509, 2026-12-19)

## 2026-12-19 — dev 04929cc

- [ ] Colliding Art/ artifacts: on a multi-disc album whose staging folder has same-named images in two subfolders (for example `CD1/album.jpg` and `CD2/album.jpg`, such as *O Brother, Where Art Thou?*), retry or run `final-move`. The move should succeed without a conflict, placing them at `Art/CD1/album.jpg` and `Art/CD2/album.jpg`, while any unique image from a subfolder still flattens to `Art/<name>`. (04929cc, 2026-12-19)
- [ ] Subfolder cover copies (`art_in_subfolders`): copy the updated `main.yaml` (it sets `art_in_subfolders: true` on `final-move`) into the profile and trust it. Run a multi-disc album with cover art to `final-move`. The review card should still say `move` / "Move album" (not "Copy album"), and the destination tree / file list should show `cover.jpg` at the album root plus copies in `Disc 1/cover.jpg`, `Disc 2/cover.jpg`, etc. Accept the move and confirm all copies exist; undo the move and confirm the `Disc N/cover.jpg` copies are removed and the original cover is restored. (04929cc, 2026-12-19)

## 2026-12-19 — dev 7283d06..73a12d6

- [ ] ReplayGain before final-write (BATCH-STEPS-20): copy the updated `main.yaml` into the profile and trust it. Run an album to `final-move`, then send it back to `final-write`. The album should go back to `final-write` without waiting at `replaygain` again, and the run log should show no second `beet replaygain` call. (1fabe5f, 2026-12-19)
- [ ] Move files after a bulk edit (LIBRARY-HUB-17 .. -23): in a temporary profile, set `ui.move_with: main.yaml#final-move` in `profile.yaml`. In Library → Browse, tick two albums, open **Edit…**, change the artist and tick **Move files to match**. Each review card should say that accepting also moves the album's folder. Accept both and check each folder moved to match the new tags, `date_added` is unchanged, and the run page lists old → new folders. **Undo this run** should move the files back and restore the tags. Set `ui.move_with` to a missing step: the checkbox should be disabled and say what is wrong. (bee36da..73a12d6, 2026-12-20)
- [ ] Out-of-place paths with `ui.move_with` (LIBRARY-HUB-24): with the same setting, open Library → Actions → **Out-of-place paths**. The card should name the folder rules it compares with, list albums outside the library folder or in a run separately, and never move them. With a broken setting, Check and Move should be disabled and the problem shown. (3b1008c, 2026-12-20)

## 2026-12-20 — dev f173e21..b571250

- [ ] Safe local cover selection (F-COVER-ADOPT): run a local-only cover search on a test album without art containing a large `back.jpg` and a 128×128 `cover.jpg`. The step should wait for review, with the back cover visible and the tiny cover under **Show hidden**. Choose the tiny image and confirm it becomes art. On another album with the same images and a valid 800×800 `folder.jpg`, automatic adoption should choose the folder image. In the main profile remove the old local provider `patterns` override, if present, to offer all JPEG and PNG folder images in review. (f173e21, 2026-12-20)
- [ ] Cover names and undo (F-COVER-ADOPT). In a temporary profile with `covers.extensions: {jpeg: jpg}`, run a local-only search on an album without art containing a small `cover.jpg`, an existing `cover-original.jpg` and a valid `Folder.JPEG`. Verify the large image becomes `cover.jpg` and the small one becomes `cover-original-2.jpg`. Undo should restore all three names and clear the album art. Repeat, change the numbered backup and verify Undo refuses without touching the files. (b571250, 2026-12-21)

## 2026-12-21 — dev 43beb38

- [ ] Tag suggestions (F-FIELD-SUGGEST). In a temporary profile, add a choice rule label for a text or list field that already has library values. Type part of a value in the Library grid, an editable review gate and Custom on single and grouped choice cards. Check that labels appear first, repeated values appear once, and free text still works. Pick a suggestion, then cancel the edit or leave the card undecided. Verify the tags and rules are unchanged. Switch profiles and check that only the new profile's values appear. (43beb38, 2026-12-21)

## 2026-12-21 — dev 79423ea

- [ ] In Library → Browse, tick two albums and open Edit…. Change two fields, remove a third and switch field lists. Check that edits survive, shared lists have separate entries and untouched mixed fields stay unchanged. Apply once and undo. Repeat with Move files to match in a temporary profile. Accept one review per album, check each folder moves once and undo the run. In Items, select all matching tracks across pages and verify a single run proposes changes only to matching tracks. (79423ea, 2026-12-21)

## 2026-12-21 — dev 47a1503

- [ ] Move conflict rename and retry (EDITION-RENAMES-9 .. -12). In a temporary profile, move two copies of one album (same artist and title) into the library so the second waits as a move conflict. Use **Rename this album and retry** and check the album moves to the folder for its new title with no extra review. Repeat with a third copy and **Rename the album in the way and retry**: the existing album gets the new title and folder first, then the waiting album moves. Rename onto a title whose folder is also taken and check the card stays with "Retried 1×" and the new title. Undo the runs and check titles and folders return. On an Unraid profile with a move conflict that was already waiting, retry it once and check the rename actions appear. (47a1503, 2026-12-21)

## 2026-12-22 — dev 858428e..b7e6ad7

- [ ] Edition review and library renames at the move (EDITION-RENAMES-3, -5, -7). In a temporary profile with `editions.rules`, add a workflow with `library.editions` (`scope: run`, `move_with: final-move`) before `final-move`. Import a second copy of an album the library already has. On the Edition review card, check the panel, the search links and Ask AI. Give the library copy a suffix and press **Apply renames**. Check the library copy is unchanged until the move. On the `final-move` card, check the yellow badge and the old → new title and folder, and that **Move all** skips it. Change the copy's title by hand and check Accept is disabled with the reason, then change it back. Check a card whose album is "already in place" (numbered `%aunique{}` folder) says it may still move. Accept and check the copy's new folder, and that the run album sits in the plain folder. Undo the run and check the copy's title and folder return. (858428e..5befd94, 2026-12-22)
- [ ] Keep both into the Edition review (EDITION-RENAMES-4, -8). On a profile with `editions.rules` and the example `main.yaml`, import a second copy of an album the library already has so it waits as a duplicate. Type a suffix for the new folder, empty the library copy's box and press **Keep both**: check no rename waits in the review queue, and the album's Edition review shows the same suffixes, the empty one included. Press Compare again and check they stay. On another import leave a box at its suggestion and check Ask AI on the Edition review can still change it. Apply renames, check the album's title before `to-staging`, and at `final-move` check the library rename warning before accepting. Undo the run. Cancel a second run before `final-move` and check the library copy is unchanged. Run `editions-check.yaml` and check it still works on the whole library. On Unraid, copy the rules files first. (edd5dd4..d56dab3, 2026-12-22)
- [ ] Edition renames in bulk and failed retries. In a temporary profile, set up one `final-move` card that renames a library copy and one plain card. Use run-wide **Accept all**: the plain card moves and the rename card stays waiting. Press **Reject all**: the rename card is not rejected. Make a library rename fail during **Rename the album in the way and retry** (for example, make the library copy's folder read-only). The original conflict card should come back with its rename actions. Make an edition comparison fail: the Edition review card should show the error. (b7e6ad7, 2026-12-22)

## 2026-12-30 — dev cf2384b

- [ ] Safety report for edition steps (B-274). On the test server, run `docker exec rifferr rifferr validate --safety --profile main /config/profiles/main/workflows/main.yaml`. The `editions` step should list three entries: `ai_request` (album fields, folder, file names and rip-log text go to the default provider for groups the rules can't tell apart, and on Ask AI), `path_sent`, and `file_move` naming `final-move` as the step that renames library albums. The workflow should still be trusted (nothing to re-trust). (cf2384b, 2026-12-30)
