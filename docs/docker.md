# Running Rifferr in Docker

The image (`ghcr.io/<owner>/rifferr`) runs `rifferr serve` with ffmpeg, `fpcalc` and the
beets plugin extras (`chroma`, `lastgenre`, `discogs`). Start from
[`docker/compose.example.yaml`](../docker/compose.example.yaml).

## First start

1. Set `RIFFERR_ALLOWED_HOSTS` to every address you will type in the browser, **with the
   port you open it on**: `nas:8765`, `192.168.1.20:8765`, `music.example.com` (behind an
   https proxy, no port). Rifferr refuses any other `Host` with `host_not_allowed`; this
   check protects against DNS rebinding and can't be turned off.
2. `docker compose up -d`. Until a password exists only `/healthz` answers; every other
   page says how to set one.
3. `docker exec -it rifferr rifferr passwd`. No restart needed; sign in at
   `http://nas:8765/` as `admin`.

## Volumes and ownership

| Path | Holds | Owner |
|---|---|---|
| `/config` | profiles, beets configs, app DB, password, sessions | `chown`ed to `PUID:PGID` at every start |
| `/music`, inboxes | your files | never changed by the entrypoint; give `PUID`/`PGID` access yourself |

Profile and workflow paths are container paths (`/music/...`, `/inbox/...`).
`rifferr` run with `docker exec` drops to `PUID`/`PGID` too, so files it writes stay yours.
Running the container with compose `user: "1000:1000"` also works; then `PUID`/`PGID` are
ignored and `EXTRA_PIP_PACKAGES` can't be used.

**Rootless Docker or Podman:** leave `PUID`/`PGID` unset. Container root is then the host
user who runs Docker, not the host's root, so Rifferr runs as container root and its files
stay yours; the log says so at start. Any other `PUID` maps to an unnamed subordinate uid on
the host (e.g. `166535`) that you can't edit as yourself.

## Environment

| Variable | Default | |
|---|---|---|
| `PUID`, `PGID` | `1000`; `0` under rootless Docker or Podman | user and group Rifferr runs as |
| `UMASK` | `022` | for new files |
| `TZ` | UTC | time zone for schedule triggers |
| `RIFFERR_ALLOWED_HOSTS` | none | addresses browsers use, comma or space separated |
| `EXTRA_PIP_PACKAGES` | none | extra Python packages, installed at every start |

Secrets (AI keys, provider tokens) go in the environment or Docker secrets; the image has
no keyring service.

## Extending the image

Third-party beets plugins: set `EXTRA_PIP_PACKAGES`, pinned (`beets-foo==1.2.3`). They are
installed at every start, so an unpinned package can change under you, and a failed install
stops the container with pip's error.

Extra system tools: build your own image on top.

```dockerfile
FROM ghcr.io/<owner>/rifferr:1.2.3
RUN apt-get update && apt-get install -y --no-install-recommends flac \
 && rm -rf /var/lib/apt/lists/*
```

## Stopping

`docker stop` sends `SIGTERM`; Rifferr stops the server cleanly. Keep `stop_grace_period`
at 30 s or more.

## Building it yourself

`docker build -f docker/Dockerfile -t rifferr .` from the repository root, then
`sh scripts/smoke_image.sh rifferr` to check it.
