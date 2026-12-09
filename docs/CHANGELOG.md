# Unreleased Changes (Agent Reference Draft)

> Agents append user-visible changes here during PRs and `testing` promotions so
> the author can write the public root `CHANGELOG.md` in their own voice.

## Unreleased
- After you retry a failed album, the run page follows the retry and shows its result. Before, it could keep showing the album as `failed`.
- AI provider addresses that write a cloud metadata IP in another form (`[::ffff:169.254.169.254]`, `2852039166`, `0xa9fea9fe`) are now blocked.
- Review stages load 15 cards at a time. Cover previews use thumbnails, and opening a profile or workflow starts with fewer requests.
- The library tag grid and album review reuse a single field editor per grid. The run page updates bursts of log lines together, and the workflow editor loads when opened.
- Library actions and bulk edits preserve Unicode in beets queries. Cover and cleanup views show file sizes in decimal units, and cleanup notes are under Add note.
- Runs that were paused for review by a version without per-album lanes show up in the review queue again after upgrading, and resume once everything in them is decided.
- Links to a review item from a run page or notification open that item's workflow again, even when the item appeared seconds earlier.
