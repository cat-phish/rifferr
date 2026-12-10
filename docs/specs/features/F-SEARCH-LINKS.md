# F-SEARCH-LINKS: Search links on review fields, and a settings section to manage them
Status: Implemented
Milestone: M5

## Context
The cover picker already links to manual search pages (`covers.search_links`, F-COVER-PICKER
COVER-PICKER-20, -21). Two gaps came up (author, 2026-11-29):

- The album check's cover (LIBRARY-MOVE-18, REVIEW-13) has no links; they are one click away,
  inside "Change cover".
- A choice review (S-TAGS-CHOOSE), such as foobar-style's `genre-bucket`, has no links at all.
  Choosing a bucket for an unfamiliar artist means opening a browser and typing the name. For
  a choice review the link should search the artist only.

The author also asked that the built-in links be removable the way Firefox's search engines
are: a list in Settings where a default can be removed, a new one added, and the defaults
restored (F-SETTINGS).

Some sites suit covers and not genres, and some choice cards need no search at all
(author, 2026-11-29). So choice links come in named lists in the profile, and a step picks
one by name or shows none (option B of three discussed).

Rifferr never fetches these URLs. They are plain links the user clicks.

## Behavior
Album-check cover:
- SEARCH-LINKS-1: The album check's cover MUST show one link per entry of the profile's
  `covers.search_links`, next to "Change cover", labelled "Search <name>". Placeholders fill
  from the album as the picker's query form fills them (COVER-PICKER-20, `cover-query`):
  `{artist}`, `{album}`, `{year}`, `{catalognum}`, `{barcode}`, `{query}`. Each opens in a
  new tab with `rel="noopener noreferrer"`.

Named link lists for choice cards:
- SEARCH-LINKS-2: `choices.search_links` in `profile.yaml` MUST be a map of named link
  lists (Interfaces). A list name matches `^[a-z][a-z0-9_-]{0,39}$`. Entries are validated as
  `covers.search_links` entries are (COVER-PICKER-21): `http(s)://` only, known placeholders
  only, none in the scheme or host, names unique within one list. Profile loading refuses a
  bad entry with its path.
- SEARCH-LINKS-3: The built-in lists MUST be two lists, `artist` and `release` (artist and
  album, `{query}`; added by the author 2026-12-03) (Interfaces). A built-in
  list the profile doesn't name is present with its built-in entries; a list the profile
  names replaces it, and an empty list shows no links. No built-in list names a field.
- SEARCH-LINKS-4: A `tags.choose` step MUST show no links unless `with.search_links` names a
  list. When it names one, each card of that step shows one link per entry, labelled
  "Search <name>". `{artist}` fills from the album's `albumartist`, or `artist` when that is
  empty; `{album}` and `{year}` from the album; `{query}` is artist and album joined by a
  space; `{catalognum}` and `{barcode}` fill as empty. Each opens in a new tab with
  `rel="noopener noreferrer"`.
- SEARCH-LINKS-5: A step whose `with.search_links` names a list the profile doesn't have
  (built-in or its own) MUST NOT fail: missing buttons must never stop an unattended run
  (CLAUDE.md non-negotiable 6). The step logs a warning naming the list and the lists
  there are, then asks as usual, and its cards show no links (-6).
- SEARCH-LINKS-6: The routes that serve a choice review (the queue and
  `GET /api/choices/{id}`) MUST include the resolved entries as `search_links`, from the
  profile as it is when served, so the UI never resolves lists or defaults itself. A list
  removed since the review was created serves no links.
- SEARCH-LINKS-7: A choice group card (F-CHOICE-GROUPS) MUST show the links when every
  review on it has the same list and the same artist, filled from that artist. Otherwise it
  shows none, and each album's own card still has them.

Settings section:
- SEARCH-LINKS-8: The Settings page MUST have a "Search links" section (SETTINGS-1 registry)
  with the cover list and each choice list. Each entry's name and URL are edited in place,
  with Move up, Move down and Remove buttons (button order is list order; author,
  2026-11-29). An Add form takes a name and a URL template. A new choice list can be added by
  name, and a list the profile added can be deleted. A validation error (-2) is shown on the
  field at fault when saving, and nothing is written.
- SEARCH-LINKS-9: The cover list and each built-in choice list MUST have "Restore defaults".
  It removes that list's key from `profile.yaml`, so it follows the built-in entries again.
  Removing the last entry of a list writes an empty list (no links), not the defaults. Each
  list is marked "default" while it follows the built-in entries.
- SEARCH-LINKS-10: The section MUST read and write through the settings routes (SETTINGS-2,
  -3): JSON only, ruamel.yaml round-trip, only `covers.search_links` and
  `choices.search_links` written, `base_hash` conflict check. A card opened afterwards
  shows the saved links.

## Interfaces
```yaml
# profile.yaml
covers:
  search_links: [...]            # unchanged (COVER-PICKER-21)
choices:
  search_links:
    artist:                      # built-in; these three are its defaults
      - {name: Discogs, url: "https://www.discogs.com/search/?q={artist}&type=artist"}
      - {name: RateYourMusic, url: "https://rateyourmusic.com/search?searchterm={artist}&searchtype=a"}
      - {name: Last.fm, url: "https://www.last.fm/search/artists?q={artist}"}
    release:                     # built-in: artist and album
      - {name: Discogs, url: "https://www.discogs.com/search/?q={query}&type=release"}
      - {name: MusicBrainz, url: "https://musicbrainz.org/search?query={query}&type=release"}
      - {name: RateYourMusic, url: "https://rateyourmusic.com/search?searchterm={query}&searchtype=l"}
      - {name: Last.fm, url: "https://www.last.fm/search/albums?q={query}"}
    # labels: [{name: Discogs, url: "https://www.discogs.com/search/?q={query}&type=label"}]
```
```yaml
# a workflow step
- id: genre-bucket
  uses: tags.choose
  with:
    search_links: artist         # a list of choices.search_links; unset: no links
```
```python
# rifferr.core.choices; SearchLink and its validator come from rifferr.core.covers
class ChoiceSettings(BaseModel):          # `choices` in profile.yaml
    search_links: dict[ListName, list[SearchLink]] = {}
    def link_list(self, name: str) -> list[SearchLink] | None: ...   # with built-ins
    def link_lists(self) -> dict[str, list[SearchLink]]: ...
# ChoiceReview gains: link_list: str | None (from the step), artist: str | None,
# search_links: list[SearchLink] (filled by the routes, -6)
```
Settings section `search_links`, values:
`{covers: {links: [SearchLink], default: bool}, choices: {<name>: {links, default, builtin}}}`.
`default: true` on save removes the key (-9); `builtin` is read-only.

UI: `searchLinkUrl` (`lib/covers.ts`) fills every link; `components/SearchLinks.tsx` draws
the buttons for the album check and the choice cards.

## Examples
foobar-style `genre-bucket` (`search_links: artist`) waits on "GBH - Punk Junkies". The card
shows "Search Discogs", "Search RateYourMusic", "Search Last.fm"; the Discogs link is
`https://www.discogs.com/search/?q=GBH&type=artist`. The `album-kind` and holiday choice
cards don't set `search_links` and show none.

The user removes RateYourMusic in Settings. `profile.yaml` gains
`choices.search_links.artist` with Discogs and Last.fm only, and the list loses its
"default" mark. "Restore defaults" removes the key again.

## Extensibility
Sites, labels and lists are profile data; which cards show links is workflow data. Adding a
site or a list is a profile edit or an Add in Settings, never code. The placeholder set is
fixed (shared with COVER-PICKER-20).

## Security & safety
- Links are plain anchors with `rel="noopener noreferrer"`; Rifferr never fetches them.
- The host can't come from a placeholder (-2), so a tag value can't send a link elsewhere.
- Field values are percent-encoded as one URL component.
- The settings routes keep the F-SECURITY checks (Host, Origin, JSON only).

## Non-goals
- Links on other fields of the album check or the tag grid.
- Fetching or scraping any result page.
- Editing links from a review card (Settings only, author 2026-11-29).
- Search-engine discovery (OpenSearch) or import from a browser.

## Open questions
- ~~Which cards show choice links?~~ Named lists in the profile, picked by name in the step
  (option B, author, 2026-11-29).
- ~~Should a step naming a missing list fail?~~ No: it warns and shows no links (author,
  2026-11-29), -5.
- ~~Are Discogs, RateYourMusic and Last.fm the right three built-in choice links?~~ Yes
  (author, 2026-11-29).
- ~~Should a field override list also be addable from the choice review itself, or only from
  Settings?~~ Settings only (author, 2026-11-29).

### As implemented (2026-11-29)
- **Settings:** `rifferr.settings.SearchLinksSection`; a section now writes through its own
  `write(data, value)` (the AI section through `write_key`), since this one spans two keys.
  An unchanged list keeps its YAML node, so its comments stay; a changed list keeps the
  comments on its entries' keys, not end-of-line comments on flow entries.
- **Tests:** `backend/tests/test_search_links.py`, `tests/worker/test_tags_choose.py`,
  `tests/api/test_choices_api.py`, `tests/api/test_settings_api.py`;
  `components/ChoiceReviewView.test.tsx`, `ChoiceGroupView.test.tsx`,
  `pages/ReviewPage.test.tsx`, `pages/SettingsPage.test.tsx`. No Playwright test yet.

## Tasks
- [x] `ChoiceSettings` in the profile model, built-in `artist` list, validation (-2, -3)
- [x] `tags.choose` `with.search_links`, unknown list fails the step (-4, -5)
- [x] resolved links in choice review payloads (-6)
- [x] links on the album-check cover (-1), choice cards (-4) and group cards (-7)
- [x] Settings "Search links" section (-8 to -10)
- [x] foobar-style `genre-bucket` uses `search_links: artist`; docs/coverage.md
- [x] tests for each behavior ID; regenerate schemas and the TS client
