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

<!-- Sections go below, oldest first. -->
