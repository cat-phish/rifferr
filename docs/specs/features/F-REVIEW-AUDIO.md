# F-REVIEW-AUDIO: Play an album's tracks on its review card
Status: Implemented
Milestone: M5

## Context
Builds on F-REVIEW-QUEUE (review cards), S-TAGS-CHOOSE (choice reviews), S-REVIEW (gates),
S-LIBRARY-MOVE (move review), F-LIBRARY-HUB (`GET /api/library`), F-WORKER WORKER-11
(read-only worker) and F-SECURITY. Architecture §2a, §8.

Deciding a genre bucket, and many other reviews, often needs a quick listen. Today the
reviewer leaves Rifferr and plays the album somewhere else. This spec adds a small player to
each album review card, served by one read-only endpoint that streams a library item's audio
file.

The server finds the file by beets item id through the profile's read-only worker, the same
way `albums.art` finds a cover (`api/routes/covers.py`). The client never sends a path.

## Behavior
### Where
- REVIEW-AUDIO-1: Every album review card MUST have a player: choice reviews (`tags.choose`,
  single and group cards' album rows), review gates (`review`), and the move review
  (`library.move`). There is no workflow option. Import decisions (F-IMPORT-UI) MUST NOT have
  one: their files aren't in the library yet and have no item ids.
- REVIEW-AUDIO-2: The player MUST load the album's track list the first time it is started or the Tracks list is expanded:
  `GET /api/library?profile=<p>&album=<album_id>&include_items=true&include_art_hash=false`
  (F-LIBRARY-HUB). It plays the tracks in disc and track order, labeled "3. Title"
  (REVIEW-4). Opening a card MUST NOT load tracks or audio. Expanding the list alone
  MUST NOT request audio.

### Player
- REVIEW-AUDIO-3: The player MUST be one compact row: play/pause, previous track, next
  track, a seek bar with the time, "+30 s", the current track's label, and a Tracks toggle.
  It starts at
  track 1, 0:00, and moves to the next track when one ends. After the last track it stops.
- REVIEW-AUDIO-4: Only one player plays at a time on the page. Starting a player MUST pause
  any other.
- Note (2026-12-19, B-230): pausing a player, by its pause button or because another player
  started (-4), also lets go of its stream (the `<audio>` element's source is removed).
  Firefox keeps a paused element's HTTP connection open, and a few of them used up the
  browser's 6 connections to the server, so the playing card's next seek or track request
  never started (it showed ⏸ but stayed silent). Play then resumes the same track where it
  was: the original file with a `#t=<seconds>` media fragment, a transcoded one with
  `&start=` (-9). This also ends a paused card's ffmpeg process, so it no longer holds one of
  the 2 conversions (-10). The first tap's silent clip is now `/silence.wav` instead of a
  `data:` URL, which the CSP (`media-src 'self'`) blocked.
- REVIEW-AUDIO-5: The player MUST keep the track list it loaded. When a track's request fails
  with `404` (file gone, or item removed), the row shows "missing" for that track and the
  player skips to the next one.

### Endpoint
- REVIEW-AUDIO-6: `GET /api/items/{item_id}/audio?profile=<name>` MUST ask the profile's
  read-only worker for the item's path (new request `items.audio`, which returns the path
  beets stores for that item id, its size and modification time). It then MUST stream the
  file with its media type from the extension (`audio/flac`, `audio/mpeg`, `audio/mp4`,
  `audio/ogg`, `audio/wav`, …; otherwise `application/octet-stream`) and support HTTP
  `Range` (`206` with `Content-Range`; `416` for a range outside the file), so seeking works.
  An unknown item id or a path that isn't a regular file on disk MUST be `404`. A read-only
  worker that is unavailable MUST be `503 preview_unavailable` (WORKER-11).
- REVIEW-AUDIO-7: The response MUST be `Cache-Control: private, no-store` and MUST NOT carry
  the file path in any header or error message.

### Formats the browser can't play
- REVIEW-AUDIO-8: The player MUST first play the original file. If the `<audio>` element
  reports a decode or "format not supported" error, the player MUST retry that track once with
  `?transcode=1`.
- REVIEW-AUDIO-9: With `transcode=1`, the server MUST run `ffmpeg` and stream MP3
  (`audio/mpeg`, 192 kbit/s CBR, `libmp3lame`). The argument list is fixed, with no shell:
  `ffmpeg -nostdin -hide_banner -loglevel error [-ss <start>] -i <path> -map 0:a:0 -vn
  -c:a libmp3lame -b:a 192k -f mp3 pipe:1`. The item path is only ever the `-i` value.
  A transcoded stream has no `Range` support. Seeking adds `&start=<seconds>` (a
  non-negative number, at most the track's length), which restarts ffmpeg with `-ss`.
- REVIEW-AUDIO-10: The server MUST kill the ffmpeg process (SIGTERM, then SIGKILL after 2
  seconds) when the client disconnects or the response ends. At most 2 ffmpeg processes may
  run per profile; a request beyond that MUST be `429` with `Retry-After: 2`, and the player
  retries once after that time.
- REVIEW-AUDIO-11: Without `ffmpeg` on `PATH`, `transcode=1` MUST be `501` (`no_transcoder`).
  The player then shows "can't play in this browser" for that track and skips it. ffmpeg is
  already in the Docker image (`docker/Dockerfile`).

### Expandable track list (B-228)
- REVIEW-AUDIO-12: The Tracks toggle MUST start collapsed each time a card opens. When
  expanded, show one row for every album track in disc and track order, with its existing
  label (e.g. "3. Title"), duration, and track artist only when it differs from the album
  artist. If the album artist is missing, show track artists when the tracks have
  differing artists. For a Various Artists compilation with individually credited tracks, every track
  artist is visible; tracks with the same artist as the album omit the repeated name.
  The list uses the same loaded track data as playback (REVIEW-AUDIO-2, -5).
- REVIEW-AUDIO-13: Choosing a track row MUST start that track at 0:00 and pause any other
  player (REVIEW-AUDIO-4). Highlight the playing track. Show the existing "missing" and
  "can't play in this browser" marks on affected rows (REVIEW-AUDIO-5, -11). The toggle and
  list work wherever REVIEW-AUDIO-1 provides a player.

## Interfaces
```
GET /api/items/{item_id}/audio?profile=<name>[&transcode=1[&start=<seconds>]]
  200 / 206 audio bytes (Range supported unless transcode=1)
  404 not_found        unknown item, file missing
  416                  range outside the file
  429 too_many_transcodes   (Retry-After: 2)
  501 no_transcoder    no ffmpeg on PATH
  503 preview_unavailable   read-only worker unavailable

Read-only worker request: items.audio {item_id} -> {path, size, mtime}
```
UI: a `ReviewPlayer` component used by the choice card, group card rows, gate card and move
card in `pages/ReviewPage.tsx`; one page-level "now playing" state for REVIEW-AUDIO-4.

The existing library query's item data supplies label, disc/track order, duration and artist,
with the album artist for comparison. The player shares one loaded track list between the
controls and expanded view. The toggle state is local to the open card.

## Examples
A genre-bucket card for "GBH - City Baby Attacked by Rats". The reviewer presses play. The
player loads the album's 14 tracks and plays "1. Sick Boy" (FLAC, streamed as is). They
press "+30 s" twice, then next. They open another card's player; the first pauses.

On an iPhone over Tailscale, a `.wma` track fails to decode. The player asks for
`?transcode=1` and plays MP3. Seeking to 2:00 requests `&start=120`.

## Extensibility
- Another backend serves audio by answering `items.audio` with a local path for its item ids.
- Fixed: the transcode format and ffmpeg arguments; the 2-process limit.

## Security & safety
- A read-only GET under the same auth, Host and Origin rules as other GETs (F-SECURITY).
- It serves only the path the library stores for that item id; the client never sends a
  path, so there is no path traversal. The path is not sent back to the client.
- ffmpeg runs with an argument list (no shell); the item path is only the `-i` input, and
  `start` is parsed as a number before use. `-nostdin` keeps it from reading the request.
- The ffmpeg process is killed on disconnect (-10), and the per-profile cap limits CPU use.
- The audio file is read with the server's own permissions; this exposes nothing a library
  browser of the same profile can't already reach.

## Non-goals
- Waveforms, playlists, volume normalisation from ReplayGain tags, or a global player that
  survives page changes.
- Playback on import decisions or in the Library tab (they could reuse the endpoint later).
- A sample mode (start partway, auto-advance after N seconds).

- Remembering whether Tracks was expanded, editing track tags, or merging this list with
  Matching tracks (`show_tracks`, CHOICE-GROUPS-12). No match markers in the player's list.

## Open questions
1. Resolved (author, 2026-12-15): transcode to MP3 192 kbit/s, not Opus. Why: MP3
   plays in every browser, including older Safari, and the stream is only for a quick listen.
2. (Answered from the code.) The read-only worker has no request that returns an item's path
   today; this spec adds `items.audio` (-6).
3. (Answered from the code.) Choice reviews don't carry the album's item ids (only matched
   tracks); gates do (`GateAlbum.items`). The player loads the track list on first play from
   `GET /api/library?album=` (-2), the same for every card type, so no review model changes.
4. Resolved (author, 2026-12-15): the cap stays fixed at 2 per profile (-10).

- B-228 (resolved by the author, 2026-12-18): when `albumartist` is missing, show
  track artists when the tracks' artists differ (REVIEW-AUDIO-12).

## Tasks
- [x] Read-only worker `items.audio` (beets backend, `FakeBackend`), with a test that an
  unknown id is not found.
- [x] `GET /api/items/{item_id}/audio`: Range, media types, `no-store`, 404/416/503 (-6, -7).
- [x] Transcoding: fixed ffmpeg argv, `start`, kill on disconnect, cap and `429`, `501`
  without ffmpeg (-9 to -11). Tests use a fake `ffmpeg` script on `PATH`; no real audio
  decode in tests beyond the fixtures.
- [x] `ReviewPlayer` component; one-player-at-a-time; skip on `404`/`501`; retry with
  transcode on decode error (-1 to -5, -8).
- [x] Regenerate the TS client.
- [x] Playwright: play on a choice card, next track, start a second card's player and see
  the first pause.

- [x] B-228: test collapsed default and lazy shared fetching with no audio on expand,
  track ordering and duration, ordinary albums and compilations, direct selection at zero,
  playing highlight, errors, and one-player-at-a-time. Check all card types in REVIEW-AUDIO-1.
