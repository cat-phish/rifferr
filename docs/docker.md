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

## Hardening

Recommended for every install (PACKAGING-16): with these, a workflow step can't change
Rifferr's own files and has no privileges beyond your files.

```yaml
    read_only: true
    tmpfs: [/tmp]
    security_opt: ["no-new-privileges:true"]
    cap_drop: [ALL]
    cap_add: [CHOWN, DAC_READ_SEARCH, KILL, SETUID, SETGID]   # rootless: leave out
```

The entrypoint needs these to switch to `PUID`/`PGID`, read `/config` and forward stop
signals. Under rootless Docker or Podman Rifferr stays container root and needs none.
Files in `/config` with another owner (say, after you change `PUID`) need `CHOWN` for one
start; the log says so. `EXTRA_PIP_PACKAGES` can't install into a read-only container:
extend the image instead (below).

## Who can reach it

Anyone who can reach the port gets the sign-in page; the password protects Rifferr.
`RIFFERR_ALLOWED_HOSTS` only stops DNS rebinding from a browser; it is not access control,
since any other client can send whatever Host it likes. That includes other containers on
the same Docker network, so:

- Compose: each compose file gets its own network already. With `docker run`, create one
  (`docker network create rifferr`, `--network rifferr`); the default `bridge` is shared
  by every container started without one.
- Reverse proxy on the same host: publish on loopback only, `127.0.0.1:8765:8765`.
- Reverse proxy in Docker: drop `ports:` and put the proxy on Rifferr's network.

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

`docker stop` sends `SIGTERM`. A run that is busy finishes the step it is in (up to 20 s),
then stops and continues with the next step when the container starts again; albums waiting
in review keep waiting. A step that takes longer is stopped with it, and its run shows as
failed after the restart: retry its albums from the run page. Keep `stop_grace_period`
(Unraid: `--stop-timeout`) at 30 s or more.

## Unraid

Unraid shares belong to `nobody:users` (99:100), so run Rifferr as 99:100.

**With the Docker Compose Manager plugin:** paste
[`docker/compose.unraid.yaml`](../docker/compose.unraid.yaml) into a new stack, adjust its
paths and `RIFFERR_ALLOWED_HOSTS`, and Compose Up. It builds the image on the server from
the repository's `testing` branch, so no registry or copying is needed. Then step 4 below.

**With Unraid's own Docker page:** the template
[`docker/unraid/rifferr.xml`](../docker/unraid/rifferr.xml) sets `PUID=99`, `PGID=100`,
`UMASK=002`, the hardening flags and a 30 s stop timeout.

1. Get the image onto the server. Without a published image, build it on another machine
   from the branch you want and copy it over:
   `docker build -f docker/Dockerfile -t rifferr:dev . && docker save rifferr:dev | gzip | ssh root@tower 'gunzip | docker load'`
2. Once, in the Unraid terminal: `docker network create rifferr` (a network of its own,
   see "Who can reach it"; the template uses it).
3. Copy the template to `/boot/config/plugins/dockerMan/templates-user/my-rifferr.xml`, then
   Docker > Add Container > Template `rifferr`. Set the paths and *Allowed hosts* (every
   address you open it on, with the port; add your Tailscale name if you use one).
4. `docker exec -it rifferr rifferr passwd`.

Profiles refer to container paths: `/music`, `/inbox`, `/staging`. A beets config's
`directory` (the library, `/music`) and `library` (`/config/...`) are container paths too.
Updating: load the new image, then *Force update* on the container. Unraid recreates it
with the same settings; `/config` keeps everything.

## Building it yourself

`docker build -f docker/Dockerfile -t rifferr .` from the repository root, then
`sh scripts/smoke_image.sh rifferr` to check it.
