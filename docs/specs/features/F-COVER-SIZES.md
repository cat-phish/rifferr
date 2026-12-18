# F-COVER-SIZES: Resolve real pixel dimensions for cover search candidates
Status: Implemented
Milestone: M5

## Context
Architecture §6 (cover search), S-COVERS-SEARCH (`COVERS-SEARCH-3`, `-4`, `-7`, `-9`,
`-11`, `-13`, `-28`, `-29`), and F-COVER-PICKER (`COVER-PICKER-6`, `-8`, `-12`).

In testing (B-201, author 2026-12-15), cover search showed many candidates as
`"size unknown"` in the picker (`frontend/src/lib/covers.ts` `sizeLabel`). Checking
`backend/src/rifferr/covers/providers.py` shows why:

- `coverartarchive`: API JSON does not include image dimensions (`width=None, height=None`).
- `itunes`: Search API returns `artworkUrl100`; the provider rewrites it to e.g.
  `1200x1200bb`, but Apple's CDN returns whatever maximum resolution exists for that
  release (sometimes smaller or non-square), so the provider leaves `width=None, height=None`.
- `discogs`: `GET /releases/{id}` includes `width`/`height`, but `GET /database/search`
  results do not, so Discogs search candidates yield `width=None, height=None`.
- `fanarttv`: API JSON does not include dimensions (`width=None, height=None`).
- Only `deezer` (1000×1000 `cover_xl`), `discogs` direct release lookup, and `local`
  (reads file headers with `sniff_image`) report dimensions today.

When `width` or `height` is `None`:
1. Ranking (`COVERS-SEARCH-7`) assigns `covers.unknown_size_score` (default `0.5`) instead
   of the candidate's real `size_score`, which can demote high-resolution CAA or fanart.tv
   covers below lower-resolution known-size candidates.
2. Hard filters (`COVERS-SEARCH-9`, `min_size` and `max_aspect_error`) cannot drop
   undersized or non-square images until download.
3. The cover picker labels those cards `"size unknown"` until the user opens the preview.

## Behavior
- COVER-SIZES-1: During `search()` (before `covers.done`), when a cover candidate has
  `width is None` or `height is None` and an `image_url`, Rifferr MUST probe its real
  JPEG/PNG pixel dimensions via `sniff_image` from a bounded header read (HTTP `Range:
  bytes=0-65535` first, with a single retry up to 256 KB when the first bytes are JPEG
  `FF D8` and the SOF marker was not reached; if a server replies `200 OK` without `Range`
  support, read at most the current probe cap and close the stream). Probing runs with at
  most 4 concurrent probes per provider, probes all yielded candidates through the
  provider's `CoverHttp` client, and preserves host allowlist, redirect host checks,
  `User-Agent`, `min_interval` throttling (same throttle for every candidate), secret
  redaction, `covers.timeout`, `covers.max_bytes`, and cancellation (COVERS-SEARCH-5,
  -26, -27).
- COVER-SIZES-2: Probed dimensions (`width`, `height`) MUST be cached in `CoverCache`
  keyed by normalized `image_url` (respecting `covers.cache_ttl` and `covers.cache_max`,
  COVERS-SEARCH-11), and whenever full image bytes are downloaded (`download()`,
  COVERS-SEARCH-13 / -20), their sniffed dimensions MUST also populate the dimension cache.
  Repeated searches or cache hits MUST reuse cached dimensions without extra HTTP requests.
- COVER-SIZES-3: Once real dimensions are known for a candidate, Rifferr MUST recompute
  its `size_score`, `score`, and hard-filter status (`too_small`, `aspect`) using the exact
  rules of `COVERS-SEARCH-7` and `COVERS-SEARCH-9` before final ranking (`covers.done` and
  `covers.search` `choose: auto`).
- COVER-SIZES-4: A probe failure (HTTP error, timeout, non-image bytes, or header needing
  more than the probe byte cap without a full download) MUST NOT fail the provider or the
  search: the candidate MUST keep `width=None, height=None` (`unknown_size_score`) and
  remain selectable as before.
- COVER-SIZES-5: The cover picker UI MUST display the resolved `<width>×<height>` label
  (instead of `"size unknown"`) and apply the real `size_score` and `filtered` status when
  candidates arrive or when `covers.done` updates them (COVER-PICKER-6, -8).
- COVER-SIZES-6: Automated tests MUST use `respx` mocks with recorded/minimal JPEG/PNG
  headers (no real network) covering: `Range` header probing for CAA, iTunes, Discogs
  search, and fanart.tv; fallback when a server returns `200 OK` without `Range` support;
  cache reuse; probe-error isolation; accurate `size_score` / hard-filter re-ranking; and
  picker label rendering.

## Interfaces
```python
# backend/src/rifferr/covers/http.py
class CoverHttp:
    async def get_header_bytes(
        self, url: str, *, max_bytes: int = 65536, headers: Mapping[str, str] | None = None
    ) -> bytes:
        """Fetch up to `max_bytes` of an image (requesting `Range: bytes=0-<max_bytes-1>`
        and reading at most `max_bytes` even if the server replies 200 OK)."""

# backend/src/rifferr/covers/cache.py
class CoverCache:
    def dimensions(self, url: str) -> tuple[int, int] | None: ...
    def store_dimensions(self, url: str, width: int, height: int) -> None: ...
```
No breaking API or schema changes: `CoverCandidate.width`, `CoverCandidate.height`,
`RankedCandidate.size_score`, `RankedCandidate.score`, and `RankedCandidate.filtered`
already exist in the OpenAPI schema and frontend types.

## Examples
1. Search for an album with an MBID (`coverartarchive` + `itunes` + `deezer`):
   - CAA yields a front cover URL with no dimensions.
   - Rifferr probes the first 64 KB with `Range: bytes=0-65535`, sniffs `1500×1500` JPEG,
     caches `(1500, 1500)` for that URL, and scores it with `size_score = 1.0` instead of
     `0.5`.
   - iTunes yields a `1200x1200bb` URL that actually serves a `600×600` image: probing
     sniffs `600×600`, scoring `size_score = 0.6` and displaying `600×600` on the card.
   - An iTunes result returning a `400×400` image is caught by `min_size` (`500`) and
     counted under `"hidden: too small"` rather than appearing as `"size unknown"`.
2. Next search (or reopening the picker) for the same release reads `(1500, 1500)` from
   `CoverCache` with zero extra image requests.

## Extensibility
- Any third-party `rifferr.cover_providers` plugin that omits `width`/`height` gets
  dimension probing and caching automatically in `covers.search` without extra provider
  code.
- Providers that already return trustworthy dimensions (such as `local` and `discogs`
  release lookup) skip probing automatically.

## Security & safety
- Probing MUST go through `CoverHttp` with the provider's host allowlist (including
  redirects), `https`-only check, `User-Agent`, secret redaction, and `covers.timeout`.
- Probe reads MUST enforce a strict byte cap (never reading an unbounded 200 OK response
  into memory) and only parse JPEG/PNG headers via `sniff_image` (never decoding full
  pixel buffers during search).
- Per-provider `min_interval` throttling (COVERS-SEARCH-26) applies to probes, so Discogs'
  1 req/s rate limit is respected (see Open question 2).

## Non-goals
- Scraping provider HTML pages to read dimensions.
- Downloading and storing full-resolution images for every unchosen candidate during
  search (only the small header prefix is read unless a candidate is actually chosen or
  previewed).
- Guessing dimensions from URL strings (such as assuming iTunes `1200x1200bb` is always
  1200×1200).

## Open questions
Resolved (author, 2026-12-17):
1. ~~When to probe (latency vs. immediate ranking)?~~ Option A: probe unknown-size
   candidates with bounded `Range` header reads (concurrency cap 4 per provider) during
   `search()` before `covers.done`, so ranking (`size_score`), hard filters, `choose:
   auto`, and picker labels are accurate immediately.
2. ~~Discogs `min_interval: 1.0` during search probing?~~ Probe all yielded search
   candidates on the same `min_interval` throttle (option a).
3. ~~JPEG EXIF headers larger than 64 KB?~~ Read 64 KB first, with a single 256 KB retry
   only when the first bytes are JPEG (`FF D8`) and the SOF marker wasn't reached yet.

## Tasks
- [x] Add bounded `CoverHttp.get_header_bytes` (`Range` + hard read cap) and `CoverCache` dimension cache (COVER-SIZES-1, -2)
- [x] Probe unknown-size candidates during search (respecting throttle, concurrency cap, cancellation, and error isolation) and recompute `size_score` / `filtered` (COVER-SIZES-1 to -4)
- [x] Populate dimension cache on full `download()` as well (COVER-SIZES-2)
- [x] Verify picker UI shows resolved dimensions and updated scores/filters (COVER-SIZES-5)
- [x] Add `respx` backend tests and frontend picker tests (COVER-SIZES-6)
- [x] Move B-201 to Done in `BACKLOG.md`; update `docs/CHANGELOG.md` and `docs/testing-checklist.md`
