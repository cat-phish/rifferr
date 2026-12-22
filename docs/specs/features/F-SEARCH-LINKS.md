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
  empty; `{album}` from its search name (-11) and `{year}` from the album; `{query}` is artist and search name joined by a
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
  (Amended 2026-12-22, F-EDITION-RENAMES EDITION-RENAMES-3: the routes that serve an Edition
  review, the queue and `GET /api/editions/{id}`, include `search_link_groups` for the
  built-in `artist` and `release` lists and `search_albums`, each copy's search name
  (SEARCH-LINKS-11), from the profile as it is when served.)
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
  `choices.search_links` and `search.album_strip` written, `base_hash` conflict check. A card opened afterwards
  shows the saved links.

### Search name (B-237, 2026-12-18)
- SEARCH-LINKS-11: The server MUST use one shared search-name function for album names in
  search links, automatic cover queries (COVERS-SEARCH-31) and the initial cover-picker
  query (COVER-PICKER-23). It removes the combined derived and manual patterns from the
  name. Apply manual regexes in their listed order first, then derived patterns in
  stable source-path and action order. Repeat both passes while a pattern removes text,
  until none removes any more. If stripping
  would leave an empty name, return the original input name. Artist and other fields
  are untouched. The stored album tag and displayed album name are unchanged.
- SEARCH-LINKS-12: Derive patterns from every workflow file in the profile and the tag
  scripts those workflows reference, including choice actions. Substitute `{{ vars.* }}`
  using the workflow's profile variables and defaults first. An action setting `album`
  from a template containing exactly one `$album` with fixed text before or after it
  contributes that literal prefix or suffix (both together when both are present).
  Match fixed text at the corresponding end of the name and escape regex metacharacters
  in that text. An action with another field or template function around `$album` MUST
  contribute no pattern and be reported as "not derived" with its source. A template
  consisting of `$album` alone contributes nothing. Changes to workflow or referenced
  script files MUST reach subsequent searches and settings reads, including searches
  outside a run.
- SEARCH-LINKS-13: `profile.yaml` MUST accept optional `search.album_strip`, a list of
  regular expressions, default empty. Combine these with the derived patterns. A matching
  expression removes its matched text; a zero-length match removes nothing. Invalid
  regexes MUST be rejected on profile load and settings save with the indexed field path.
- SEARCH-LINKS-14: The queue and individual choice-review route MUST serve the search name
  as `search_album`, derived on the server from the review's album name and current profile.
  Existing stored reviews MUST work without a stored search name. Search links on choice
  cards use it for `{album}` and the album part of `{query}`. All album-check and picker
  links use the search query returned by the server (COVER-PICKER-23). The browser never
  derives strip patterns from workflow files or raw album tags.
- SEARCH-LINKS-15: Settings → Search links MUST show an editable manual strip list and
  read-only derived patterns with their workflow step or script source, including actions
  reported as "not derived". Reads and saves follow SEARCH-LINKS-8..10 and SETTINGS-11.
  A successful save affects subsequently served cards and searches.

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

```yaml
# profile.yaml
search:
  album_strip: ['\s*\(Deluxe.*\)$']  # optional; [] by default
```
The served choice-review payload adds `search_album: str`. The existing `cover-query`
response carries the search name in `query.album` (COVER-PICKER-23). Settings section
`search_links` adds editable `album_strip: list[str]` and read-only derivation results
with source, literal pattern when derived, and reason when not derived.

## Examples
foobar-style `genre-bucket` (`search_links: artist`) waits on "GBH - Punk Junkies". The card
shows "Search Discogs", "Search RateYourMusic", "Search Last.fm"; the Discogs link is
`https://www.discogs.com/search/?q=GBH&type=artist`. The `album-kind` and holiday choice
cards don't set `search_links` and show none.

The user removes RateYourMusic in Settings. `profile.yaml` gains
`choices.search_links.artist` with Discogs and Last.fm only, and the list loses its
"default" mark. "Restore defaults" removes the key again.

- Workflows setting `album` to `$album (Vinyl)` and `$album (Anthology)` yield two
  literal suffix patterns. `X (Anthology) (Vinyl)` searches for `X`, even from the library hub.
- `$kind_artists - $album` is reported as "not derived". A real title `A - B` is preserved.
- A manual pattern can remove a legacy edition suffix. With no matching pattern, the
  original title is used, including real titles ending in parentheses.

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

- Stripping artist names or any non-album field, changing album tags, reading the
  pre-run album name from the journal, or adding a `%regex_replace` template function.

## Open questions
- ~~Which cards show choice links?~~ Named lists in the profile, picked by name in the step
  (option B, author, 2026-11-29).
- ~~Should a step naming a missing list fail?~~ No: it warns and shows no links (author,
  2026-11-29), -5.
- ~~Are Discogs, RateYourMusic and Last.fm the right three built-in choice links?~~ Yes
  (author, 2026-11-29).
- ~~Should a field override list also be addable from the choice review itself, or only from
  Settings?~~ Settings only (author, 2026-11-29).

B-237 draft interface choices: `search_album` on choice reviews, existing `query.album`
on cover-query. Derivation can be computed on demand or cached with invalidation, provided
an edited workflow or script is reflected on the next use.

- B-237 (resolved by the author, 2026-12-18): manual regexes take precedence over
  derived patterns (SEARCH-LINKS-11).

### As implemented (B-237, 2026-12-18, choice cards and Settings)
- **Code:** `rifferr.core.search_name` (pure: `album_pattern`, `action_patterns`,
  `search_name`, `SearchSettings` for `search.album_strip`) and `rifferr.search_names`
  (reads the profile's `workflows/` files, their called files and the `scripts/` files
  `tags.script` steps name, on every call). Derived from `set: {album: ...}` actions in
  `tags.script` steps (inline and file) and `tags.choose` options. Prefix and suffix
  together become one pattern `^<prefix>|<suffix>$`, so each end is removed on its own.
  Regexes run with the `regex` package and a 0.5 s timeout per name, as script regexes do.
- **API:** choice reviews served with `search_album` (null when the review has no album).
  `SettingsView.derived_album_strip` lists the derived results for the `search_links`
  section only; `values.album_strip` is the editable list.
- **Tests:** `backend/tests/test_search_names.py`, `tests/test_search_links.py`,
  `tests/api/test_choices_api.py`, `tests/api/test_settings_api.py`;
  `components/ChoiceReviewView.test.tsx`, `pages/SettingsPage.test.tsx`.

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

- [x] B-237: shared derivation/strip tests for literal prefixes, suffixes, variables, dynamic
  templates, all profile workflows/scripts, stacked patterns, empty fallback and live edits.
- [x] B-237: profile regex validation and Settings round-trip/conflict tests; choice queue,
  single choice and cover search links use the server-computed name; regenerate schemas/API.
