# Unreleased Changes (Agent Reference Draft)

> Agents append user-visible changes here during PRs and `testing` promotions so
> the author can write the public root `CHANGELOG.md` in their own voice.

## Unreleased
- Workflow steps can set `batch:` (`idle_after`, default `5m`; `chunk`, default the CPU count). Only `beets.command` and `shell` with `per: album` and `emits: none` may. Albums that reach a batch step wait there ("parked", hold kind `batch`) instead of running it; albums the step's `when:` doesn't match go on. A run whose only waiting albums are parked has the new state `waiting_batch`: it sends no notification and nothing appears in the review queue. Cancelling the run ends parked albums `cancelled`, and a parked album can be sent back to an earlier review step. Running the parked albums together is not built yet.
- Album review cards (choices, group card rows, review gates and library moves) have a small player: play, previous, next, seek, "+30 s". It loads the album's tracks only when you press play, plays one card at a time, and skips a track whose file is gone ("missing"). A track the browser can't decode (for example `.wma` on an iPhone) is played again as MP3 converted by `ffmpeg` on the server (`?transcode=1`; seeking adds `&start=`). At most 2 conversions run per profile; without `ffmpeg` the track shows "can't play in this browser" and is skipped. If the browser refuses to start playback, the player says to press play again. The audio comes from the new `GET /api/items/{item_id}/audio`, which supports HTTP Range for seeking.
- Cards that list matching tracks (`show_tracks`) say how many of the album's tracks match ("1 of 12 tracks match") and mark the part of each title the query matched. Backends can add this through an optional `match_spans` method; beets does it for regex and substring terms on `title`.
- A `tags.choose` option may have `actions: []`. It is always offered, says "Changes nothing", and choosing it leaves the album as is. It is never remembered, and with `when_single: auto` it sends the album to review. Options that change an album field now say they apply to the whole album and give the track count. In the example `main.yaml`, `holiday-check` preselects Christmas or Halloween only when at least half the tracks match, and "Not a holiday album" otherwise.
- After you retry a failed album, the run page follows the retry and shows its result. Before, it could keep showing the album as `failed`.
- AI provider addresses that write a cloud metadata IP in another form (`[::ffff:169.254.169.254]`, `2852039166`, `0xa9fea9fe`) are now blocked.
- Review stages load 15 cards at a time. Cover previews use thumbnails, and opening a profile or workflow starts with fewer requests.
- The library tag grid and album review reuse a single field editor per grid. The run page updates bursts of log lines together, and the workflow editor loads when opened.
- Library actions and bulk edits preserve Unicode in beets queries. Cover and cleanup views show file sizes in decimal units, and cleanup notes are under Add note.
- Runs that were paused for review by a version without per-album lanes show up in the review queue again after upgrading, and resume once everything in them is decided.
- Links to a review item from a run page or notification open that item's workflow again, even when the item appeared seconds earlier.
- Albums with a `group_when` rule stay out of group cards and show on their own.
- Send-back dialogs list stopped jobs and offer "Send back anyway". The label now says changed files may hold outside edits too.
- Artist variant review warns about library renames on grouped cards, waiting choice cards update live, and the ignore list and "Different artists" pairs work as described in the spec.
- Library moves file collabs, compilations and splits under `ᐧ`-prefixed folders. Each album has its own destination tree and a combined tree, with level cycling.
- Live, EP and Single suffixes in brackets or parentheses are normalized the same way as plain suffixes.
- AI tag suggestions run up to `ai.concurrency` at once. Reviews still open in album order.
- Symlinks are refused by promote and adopt.
