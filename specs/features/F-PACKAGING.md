# F-PACKAGING: PyPI package with the frontend, and the Docker image
Status: Approved
Milestone: M5

## Context
Architecture §8 (install modes, Docker mode) and §10 (distribution). M5 is done when Rifferr
installs from PyPI and runs from the Docker image (`docs/roadmap.md`). Today the API serves
`frontend/dist` from the repository only (`api/app.py` `REPO_FRONTEND`), so an installed
wheel has no UI, and `docker/` doesn't exist. Default paths already follow XDG natively and
`RIFFERR_CONFIG_DIR` / data dir for `/config` (`profile_store.py`), and `/healthz` exists.

## Behavior
### PyPI (native)
- PACKAGING-1: The wheel MUST contain the built frontend at `rifferr/web/` (package data), and
  `rifferr serve` MUST serve it when no repository build exists. A repository `frontend/dist`
  still wins in a checkout, so `pnpm build` keeps working in development.
- PACKAGING-2: The release build MUST run `pnpm build` and fail when the frontend build or the
  bundled copy is missing; an sdist MUST also contain the built frontend, so a build from the
  sdist needs no Node.
- PACKAGING-3: `uv tool install rifferr` MUST give a working `rifferr` with beets pinned as
  today. The beets plugin extras (`chroma`, `lastgenre`, `discogs`, `plugins`) stay installable
  with `uv tool install 'rifferr[plugins]'`.
- PACKAGING-4: `rifferr doctor` MUST report the system tools a profile's config needs (ffmpeg
  for `replaygain` with the ffmpeg backend, `fpcalc` for `chroma`; cover resizing uses Pillow, so
  no image tool) and missing Python packages for enabled beets plugins (the
  existing B-067 check), and exit non-zero when one is missing. `rifferr serve` logs the same
  report at startup and keeps running.
- PACKAGING-5: The version MUST come from one place (the git tag at release, `0.0.0.dev`
  otherwise), and `rifferr --version` and `/healthz` report it.
- PACKAGING-6: Every dependency in the wheel, the frontend bundle and the image MUST have an
  AGPL-compatible license; the build writes a third-party license list into the wheel
  (`rifferr/web/licenses.txt` for the frontend, `rifferr/LICENSES.md` for Python) and the image.

### Docker
- PACKAGING-7: `docker/Dockerfile` MUST build a multi-stage image: Node stage builds the
  frontend, a uv stage builds the wheel, and the runtime stage (Debian slim, Python 3.12+)
  installs the wheel with `[plugins]` plus ffmpeg, chromaprint (`fpcalc`) and `tini`.
- PACKAGING-8: The entrypoint MUST run Rifferr as `PUID`/`PGID` (defaults: PACKAGING-14), creating
  the user and group when needed and `/etc` is writable, and `chown`ing only `/config` (never `/music` or inboxes),
  then drop root with `setpriv`/`gosu` before starting. `UMASK` (default `022`) is applied.
  Running the container as a non-root user directly (`user:` in compose) MUST also work,
  with the entrypoint skipping the switch.
- PACKAGING-9: The image MUST set `RIFFERR_CONFIG_DIR=/config` and the data dir under
  `/config`, expose port 8765, declare volumes `/config` and `/music`, and start
  `rifferr serve --host 0.0.0.0 --no-browser --await-password`.
- PACKAGING-9a: `--await-password` (used by the image; native `serve` without it is
  unchanged and still refuses a non-localhost bind without a password) MUST let `serve` start
  on a non-localhost bind while no password exists. Until one exists, only `/healthz` answers;
  every other route MUST return 503 with a message saying how to set one
  (`docker exec -it rifferr rifferr passwd`), and the same line MUST be logged at startup.
  Host-header, Origin and JSON-only checks stay on. Once `rifferr passwd` writes a password,
  the server MUST require sign-in for every route without a restart. `--await-password` MUST
  be refused with `--no-auth`.
- PACKAGING-10: The image MUST have a `HEALTHCHECK` on `/healthz` and stop gracefully on
  `SIGTERM` (pause running steps, resume them on the next start, architecture §8) within the
  compose default stop timeout or a documented `stop_grace_period`. If the server doesn't yet
  pause and resume runs on shutdown, that is a separate F-WORKER change this spec depends on.
- PACKAGING-11: `docker/compose.example.yaml` MUST show `/config`, `/music`, one inbox mount,
  `PUID`/`PGID`, `TZ`, the port, and a reverse-proxy note; profile paths in the example refer
  to container paths.
- PACKAGING-12: Extending the image for extra tools MUST be documented (`FROM` the image plus
  `apt-get install`). Extra Python packages (third-party beets plugins) come from
  `EXTRA_PIP_PACKAGES` (B-073, author's choice): the entrypoint installs them before dropping
  to `PUID`/`PGID`, the docs say to pin versions, and a failed install stops the container
  with the pip error.

- PACKAGING-14: When `PUID` or `PGID` is unset, the entrypoint and `rifferr` in the image
  MUST pick the default from the container's user namespace (`/proc/self/uid_map`): `0`
  when container root maps to a non-root host uid (rootless Docker, rootless Podman,
  `userns-remap`), because container root is then the host user who runs Docker and any
  other uid maps to an unnamed subordinate uid; otherwise `1000`. A set value always wins.
  When it picks `0`, the entrypoint MUST say so in one log line.
- PACKAGING-15: `docs/docker.md` and `docker/compose.example.yaml` MUST explain rootless
  Docker and Podman: leave `PUID`/`PGID` unset (or set `0`), and container root there is
  the host user, not the host's root.
- PACKAGING-16: The image MUST run with a read-only root filesystem (tmpfs `/tmp`),
  `no-new-privileges` and all capabilities dropped when `PUID`/`PGID` are `0` (rootless);
  with other ids it MUST need only `CHOWN`, `DAC_READ_SEARCH`, `KILL`, `SETUID` and
  `SETGID`. The entrypoint MUST change the owner only of `/config` files with another owner
  (so a start where none have one needs no `CHOWN`), and MUST refuse `EXTRA_PIP_PACKAGES`
  in a read-only container with a message naming the extended-image route (PACKAGING-12).
  `docs/docker.md` and the compose example MUST show these settings.
- PACKAGING-17: `docs/docker.md` and the compose example MUST say that the Host allowlist
  only stops DNS rebinding and is not access control: the password guards every client
  that can reach the port, including other containers on the same Docker network. They
  MUST show publishing on `127.0.0.1` for a reverse proxy on the same host, and a network
  of Rifferr's own otherwise.
- PACKAGING-18: The repository MUST ship an Unraid template (`docker/unraid/rifferr.xml`)
  with `PUID` 99, `PGID` 100 (Unraid's `nobody:users`, which own its shares), the
  PACKAGING-16 hardening flags and a 30 s stop timeout, and `docs/docker.md` MUST say how to
  install it, and a compose file for Unraid's Compose Manager (`docker/compose.unraid.yaml`)
  with the same settings that builds the image from the repository. The image's own default
  stays 1000 (PACKAGING-14), which most other hosts use.

### Release
- PACKAGING-13: A CI job on `v*` tags on `main` MUST build the wheel and sdist and the image
  for linux/amd64 (arm64 later, BACKLOG), run a smoke test against each (install the wheel in a clean
  venv, `rifferr --version`, start `serve` on a temp profile, `GET /healthz` and `/`; start
  the image with a temp `/config`, check the health status and the files' owner), and publish
  only when the smoke tests pass.

## Interfaces
```
docker/
  Dockerfile
  entrypoint.sh
  compose.example.yaml
backend/src/rifferr/web/      # built frontend, generated at build time, not committed
backend/src/rifferr/cli/doctor.py
scripts/build_release.py      # pnpm build → copy to rifferr/web → uv build → license lists
```
Environment (image): `PUID`, `PGID`, `UMASK`, `TZ`, `EXTRA_PIP_PACKAGES`,
`RIFFERR_ALLOWED_HOSTS` (the names browsers use, with port; each becomes `--allowed-host`),
`RIFFERR_CONFIG_DIR=/config`.

## Examples
```yaml
# docker/compose.example.yaml
services:
  rifferr:
    image: ghcr.io/<owner>/rifferr:latest
    environment: { PUID: "1000", PGID: "1000", TZ: "Europe/Berlin" }
    volumes:
      - ./config:/config
      - /srv/music:/music
      - /srv/downloads/complete:/inbox
    ports: ["8765:8765"]
    restart: unless-stopped
```

## Extensibility
Users extend the image with extra tools and beets plugins (PACKAGING-12). Plugins installed
with `--with` natively or into the image's environment are found through entry points as
today.

## Security & safety
- The image never runs Rifferr as root (PACKAGING-8) and never `chown`s the music or inboxes.
- Non-localhost binding still needs a password (F-SECURITY); the image doesn't weaken that,
  and no default password exists. Under `--await-password` nothing but `/healthz` answers
  until a password is set (PACKAGING-9a; author's decision 2026-11-30).
- No secret is baked into the image; secrets come from env or Docker secrets.
- The release pipeline runs gitleaks over the build context and the license check (PACKAGING-6).

## Non-goals
- Desktop wrapper (pywebview/Tauri): later (architecture §10).
- Windows/macOS installers; Homebrew/AUR packages.
- An image variant with a GPU or local LLM.

## Open questions
1. ~~Image registry~~ Decided 2026-11-30 (author): `ghcr.io/<owner>/rifferr` only. Still open:
   who owns the PyPI name `rifferr` (is it free and registered)?
2. ~~Base image~~ Decided 2026-11-30 (author): Debian slim.
3. ~~No password in the container~~ Decided 2026-11-30 (author): start, serve only `/healthz`,
   log how to set a password (PACKAGING-9a).
4. ~~ImageMagick?~~ Not needed: covers resize with Pillow (`covers/resize.py`).
5. ~~arm64~~ Decided 2026-11-30 (author): amd64 only first; arm64 in BACKLOG.
6. ~~Release trigger~~ Decided 2026-11-30 (author): `v*` tags on `main`.

## Tasks
- [x] Frontend bundled in the wheel and sdist; serve fallback
- [ ] `rifferr doctor`; startup report
- [x] Single-source version
- [x] License lists
- [x] Dockerfile, entrypoint (PUID/PGID/UMASK), compose example, docs
- [x] Rootless Docker and Podman: default IDs and docs (PACKAGING-14, -15)
- [x] Read-only, capability-free container; port exposure docs (PACKAGING-16, -17)
- [x] Unraid template and docs (PACKAGING-18)
- [x] Graceful stop and health check in the image; runs resume on the next start (F-WORKER WORKER-14, -15)
- [x] Release CI with smoke tests (not yet run on GitHub)
