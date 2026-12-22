# rifferr — Technical Overview (Agent Reference Draft)

> This file is maintained by agents as a factual reference for when the author
> writes or updates the human-owned root `README.md`.

## What It Does
Rifferr is a local web app for building and running music-import workflows, with
beets as its library backend. A workflow is a YAML file that chains steps: beets
imports, tag scripts, shell commands, cover-art search, optional AI tagging, and
human review.

- Runs start by hand or from a trigger (folder watch, schedule, webhook).
- Tag changes are ChangeSets. Each one is journaled before it is applied, so it
  can be undone.
- An album that needs a decision waits in the review queue. Other albums in the
  same run keep going.
- When a library move finds its destination folder taken, the move conflict card
  can change an album title and retry in one step: **Rename this album and retry**,
  or **Rename the album in the way and retry**, which also moves that other album to
  the folder for its new title. Both changes are journaled, so **Undo this run**
  puts titles and folders back.
- In Library → Browse, tick albums or tracks and choose **Edit…**. Switch between
  grid columns and all fields with a value, or add a flexible attribute. Shared
  values include pending edits. Clearing text sets an empty string. **Remove field**
  deletes the field. Choose **Add pending edits** and then **Apply** to save together.
  Selecting all matches or choosing **Move files to match** starts one reviewed run.
- In the Library grid, Edit… form, editable review gates and individual or grouped Custom
  choices, type part of a text or list value to see suggestions. Rifferr shows
  matching choice rule labels from this profile first, then values used in its
  library. For example, typing `pu` can offer both `Punk` and `Pop Punk`. You can
  also enter a new value. Picking a suggestion only fills the editor.
- Automatic local cover selection checks the image's name, size and shape. A
  `covers.search` step can set `adopt_names` (default `["cover.*", "folder.*"]`).
  The cover picker still offers images matching the local provider's patterns.
  Its Show hidden option includes images that fail the size or shape filters.
- In `profile.yaml`, set `covers.extensions` to `{jpeg: jpg}` to give local
  `.jpeg` and `.JPEG` covers a `.jpg` name. Both example profiles use this map.
  Without a map the extension stays the same. The image format stays the same
  in either case. If `cover.jpg` is taken, the old file becomes `cover-original.jpg`
  or `cover-original-2.jpg` if needed. Undo restores the names and previous cover.
- AI steps only propose changes. A person approves them.
  An AI suggestion step can also send a track field, for example `tracks.artist` in
  `with.ai.context`. The AI then gets the track artists of a compilation whose album
  artist is "Various Artists": the 20 that are on the most tracks, then "and N more".
  On a choice card with AI, **Ask a question** sends one question about that album, with
  the same album data as Ask AI, and shows a plain-text answer with its token use. The
  answer never changes the card. The last 10 answers stay on the card until it is decided.
- Album review cards have a small player, so you can listen before you decide. Files
  the browser can't play are converted to MP3 by `ffmpeg` on the server (at most 2 at
  once per profile). Without `ffmpeg` on `PATH` those tracks are skipped. The Docker image
  includes it.
  Its **Tracks** button opens the album's track list: click a track to play it from the
  start. A track's artist is shown where it differs from the album artist, so you can see
  who is on a compilation.
- A step marked `batch:` waits until albums from several runs have reached it, then runs
  once for all of them, for example `beets.command replaygain -a` across many albums. The
  batch starts when the review queue is empty, after `idle_after` (default 5 minutes)
  with no changes, or with **Run now** on the Pipeline tab. A failed chunk runs again
  album by album, so a batch `beets.command` must be safe to run twice: `replaygain`,
  `fetchart` and `mbsync` are, `move` is not.

## Architecture at a Glance
See [architecture.md](architecture.md) and [glossary.md](glossary.md).

## Running Locally
Needs Python 3.12 or newer, `uv`, and `pnpm`. See
[getting-started.md](getting-started.md) for a walkthrough.

```bash
cd backend && uv sync --extra plugins    # without the extra, beets matching is worse
cd ../frontend && pnpm install
cd ../backend && uv run rifferr serve --dev    # backend plus the Vite dev server
```

The server listens on `127.0.0.1:8765` by default (`--host`, `--port`).

## Deployment
Run the Docker image, starting from `docker/compose.example.yaml`. It needs:

- a `/config` volume (profiles, beets configs, app database) and your music folders;
- `RIFFERR_ALLOWED_HOSTS`, listing every `host:port` you type in the browser;
- a password, set once with `docker exec -it rifferr rifferr passwd`.

Secrets such as AI keys go in the environment or Docker secrets. Full details:
[docker.md](docker.md).
