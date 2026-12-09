# F-API: HTTP API, SSE event stream and app DB (M0 slice)
Status: Implemented
Milestone: M0

## Context
The React UI and the CLI both talk to a FastAPI server bound to localhost
(architecture §8). The server owns the app DB (SQLite, WAL; `rifferr.appdb`,
introduced by F-WORKER) holding jobs, events and trusted files. In M0 the run
record is the job row (one job per run); runs are submitted through
`WorkerSupervisor`, which also decides trust (SECURITY-10). Progress is pushed over Server-Sent Events; the UI
never polls (AGENTS.md conventions). The OpenAPI document generates the
frontend's TypeScript types (DEV-TOOLING-10).


M1 additions (API-18) are specified in [S-TAGSCRIPT](../steps/S-TAGSCRIPT.md) (approved 2026-11-11) and implemented with it.
## Behavior
- API-1: The app DB MUST be the SQLite file at `profile_store.app_db_path()` (F-WORKER), opened in WAL mode. Schema changes MUST be numbered, hand-written SQL files (`rifferr/migrations/NNN_name.sql`, stdlib `sqlite3` only), applied in order at startup and recorded in a `schema_version` table. `001_init.sql` MUST create the tables F-WORKER and F-SECURITY already use, so existing DB files upgrade without loss.
- API-2: `GET /api/profiles` MUST list profiles (name, backend, var names) without secret values or references' targets.
- API-3: `GET /api/workflows?profile=` MUST list workflow files for a profile with name, path, validity, content hash and trust status; `GET /api/workflows/{name}?profile=` MUST return the raw YAML, its hash and validation errors. A workflow's `name` is its file stem in the profile's `workflows/` folder. A name containing `/`, a backslash or `..`, or a stem shared by a `.yaml` and a `.yml` file, MUST be an error (`invalid_workflow_name`, `ambiguous_workflow_name`).
- API-4: `POST /api/workflows/{name}/validate` MUST return validation errors (C-WORKFLOW) and the static safety report (SECURITY-11).
- API-5: `POST /api/runs` with `{profile, workflow, vars?}` MUST read the workflow file as bytes (F-SECURITY), validate it against the step registry and the profile's vars (without backend capabilities: the server never loads beets; the worker re-validates in full), submit it through `WorkerSupervisor.submit_run` (which stores the text and decides trust) and return `201` with the run id. Validation failures MUST return `422 validation_failed` with the errors and create no run.
- API-6: `GET /api/runs?profile=&limit=` and `GET /api/runs/{id}` MUST return run summaries and detail (state, trusted, steps with status, timestamps, workflow name and hash). Step statuses MUST be derived from the run's persisted events over the step list of the stored workflow text, so a queued run shows its steps as `pending`.
- API-7: `POST /api/runs/{id}/cancel` MUST request cancellation and return `202`.
- API-7a: `POST /api/runs/cancel-all {profile, workflow?}` MUST request cancellation of every
  queued, running or waiting run of the profile (only that workflow's when given), as API-7
  does one by one, and return `202 {cancelled: [run ids]}`; finished runs are left alone.
  The Runs page MUST offer "Cancel all unfinished (N)" when N > 0, for its workflow filter,
  behind a confirmation naming N (author, 2026-12-03).
  `GET /api/runs/unfinished-count?profile=&workflow=` returns N as a JSON integer.
  It counts every unfinished run in scope, including runs outside the recent runs list.
- API-8: `GET /api/runs/{id}/events` MUST be an SSE stream: it first replays persisted events after `Last-Event-ID` (or from the start), then streams live events; each SSE message's `id` is the event `seq`, `event` is the event type, `data` is the event JSON. The server MUST subscribe before replaying and drop duplicates by `seq`, so no event is lost or repeated. The stream MUST close after sending `run.finished` (immediately for a finished run); clients close their EventSource when they receive it. A retry or reopen restarts a finished run: the replay MUST leave out the `run.finished` events from before the restart. Idle streams MUST send a `: keepalive` comment every 15 seconds.
- API-9: `GET /api/events` MUST be an SSE stream of run-level events (`run.started`, `run.finished`) across all runs for the dashboard.
- API-10: Every request and response body MUST be a Pydantic model so the OpenAPI document fully describes it; `GET /openapi.json` MUST be available to the frontend build.
- API-11: Errors MUST use one envelope `{error: {code, message, details?}}` with stable `code` strings, including the rejections of the F-SECURITY middleware. M0 codes: `host_not_allowed`, `cross_origin`, `unsupported_media_type`, `unauthenticated`, `invalid_token`, `not_found`, `invalid_workflow_name`, `ambiguous_workflow_name`, `validation_failed`, `hash_mismatch`, `bad_request`.
- API-12: All routes MUST sit behind the F-SECURITY middleware stack.
- API-13: The built frontend MUST be served from `/` by the same server, from a configurable directory (default `frontend/dist`); without a build, `/` MUST show a short page saying how to build it. With a build, `GET` paths outside `/api`, `/auth`, `/healthz` and `/openapi.json` that match no file MUST get `index.html`, so client-side routes survive a reload (added for F-UI-SHELL). In `--dev` mode the Vite dev server serves the UI and proxies `/api`, `/auth` and `/healthz` to the backend, and the backend MUST additionally accept the Vite origin (`http://localhost:<vite port>`, `http://127.0.0.1:<vite port>`) in the Origin check. Only with `--dev`; Host, JSON and auth checks are unchanged (author approved this dev-only exception 2026-11-11).
- API-14: `POST /api/workflows/{name}/trust?profile=` with `{sha256}` MUST trust that exact content (SECURITY-12, the UI's confirm after showing the safety report). If the file's current hash differs, it MUST return `409 hash_mismatch` and trust nothing. The route trusts in the request's profile only, and MUST refuse (422 `validation_failed`) a workflow that fails validation, as `rifferr trust --profile` does.
- API-15: `create_app(settings)` MUST open the app DB and apply migrations, create the `WorkerSupervisor`, generate the local token and write the token file at startup, and on shutdown stop the workers (WORKER-8) and remove the token file.
- API-16: `GET /api/workflows` and `GET /api/workflows/{name}` MUST include the workflow's declared vars (`name`, `default`, `description`, `profile_value`) and, as `missing_vars`, the vars without a default that the profile doesn't set. Missing vars MUST NOT make a workflow invalid (they are supplied at start); every other validation error still does. `POST /api/runs` still fails with `422 validation_failed` if they are missing from the request (added for F-UI-SHELL).
- API-17: `POST /api/runs` MAY carry `sha256`; if the workflow file's current hash differs, the server MUST return `409 hash_mismatch` and queue nothing (added for F-UI-SHELL).
- API-18: `GET /api/profiles/{profile}/scripts` lists script files (name, hash, valid, errors); `GET …/scripts/{name}` returns text and hash; `PUT …/scripts/{name}` `{text, sha256?}` saves, with `409 hash_mismatch` if `sha256` is given and differs from the file on disk. Names follow the workflow stem rules (API-3) and stay inside `scripts/` (added for S-TAGSCRIPT).
- API-19: `GET /api/profiles/{p}/beets-config` MUST report whether the profile's beets config runs code: the keys found, the SHA-256 (BEETS-IMPORT-18) and whether it is trusted. `POST /api/profiles/{p}/beets-config/trust` with `{sha256}` MUST trust exactly that hash for the profile, answering `409 hash_mismatch` and trusting nothing if the config changed (SECURITY-12, -14).
- API-20: `VarInfo.profile_value` MUST be `"(set by the profile)"` for a profile var that uses `{{ env.* }}`, directly or through another var.

## Interfaces
```
GET    /healthz
GET    /auth/exchange?token=
GET    /api/profiles
GET    /api/workflows?profile=
GET    /api/workflows/{name}?profile=
POST   /api/workflows/{name}/validate?profile=
POST   /api/workflows/{name}/trust?profile=     {sha256}
POST   /api/runs                       {profile, workflow, vars?}
GET    /api/runs?profile=&limit=
GET    /api/runs/{id}
POST   /api/runs/{id}/cancel
GET    /api/runs/{id}/events           (SSE, honors Last-Event-ID)
GET    /api/events                     (SSE)
```
DB tables (M0): `schema_version`, `jobs` (also the run record: adds `workflow`,
`workflow_hash`, `started_at`), `events`, `trusted_files`. A `settings` table waits until
there is a setting to store.

As implemented:
- `rifferr.api.app`: `ApiSettings(port, host, no_auth, dev, vite_port, frontend_dir, config_root,
  db_path, token, worker_command, registry, keepalive, write_token)`; `create_api(settings)` returns
  the bare FastAPI app (used for `openapi.json` export), `create_app(settings)` wraps it in
  `security.secure()`. `/healthz` is public; `/openapi.json` sits behind auth like everything else.
- `rifferr.api.routes.{profiles,workflows,runs}`, `rifferr.api.sse` (per-run replay + live stream,
  dashboard stream), `rifferr.api.state` (`EventHub`, `ServerState`, the `State` dependency),
  `rifferr.api.errors` (`ApiError`, handlers), `rifferr.api.models`.
- A profile that exists but fails to load answers `422 validation_failed` in workflow and run
  routes; `GET /api/profiles` lists it with `error` set.
- Run step statuses are folded from events; steps still `pending` in a finished run read
  `skipped`, steps still `running` read `cancelled`.
- `/api/events` starts with a `: connected` comment so clients see the stream open.
- Tests drive the never-ending `/api/events` stream through the ASGI interface directly, not
  uvicorn, because the test network guard blocks loopback TCP too (DEV-TOOLING-7). uvicorn stays
  a runtime dependency for `rifferr serve` (F-CLI).
- API-16: `check()` fills missing vars with placeholders for listing and detail, so only the
  start request reports them (422). API-17: the hash check runs before validation.
- API-13 SPA fallback (`SpaStaticFiles`) serves `index.html` only for `GET`/`HEAD` page
  navigations (`Accept: text/html`); missing assets and server paths keep their 404.
- Extended by F-TRIGGERS: `POST /hooks/{profile}/{name}`, `GET /api/profiles/{profile}/triggers`, `POST /api/profiles/{profile}/webhooks/{name}/secret`; `RunCreate.input`, `RunSummary.trigger` / `.input`; `/api/events` also carries `trigger.*` events.

## Examples
SSE message:
```
id: 7
event: run.step.log
data: {"seq":7,"ts":"2026-11-11T12:00:03Z","run_id":"…","type":"run.step.log","step_id":"list-files","data":{"stream":"stdout","line":"total 12"}}
```

## Extensibility
Step types cannot add routes in M0. Event `data` shapes are owned by the emitting step and documented in its spec.

## Security & safety
- No secrets in any response (PROFILE-5).
- SSE endpoints are GETs but still require auth (SECURITY-7).

## Non-goals
- Review queue, journal, tag grid routes (M1). Webhooks (M2).
- Workflow editing/saving routes (later; round-trip save exists in C-WORKFLOW).
- Event pruning (B-021); M0 keeps events forever.
- `rifferr serve` and opening the browser (F-CLI).

## Open questions
- ~~Migrations?~~ Resolved 2026-11-11 (author): numbered SQL files, stdlib only (API-1).
- ~~Event retention?~~ Resolved 2026-11-11 (author): forever in M0; pruning → B-021.
- ~~Workflow addressing?~~ Resolved 2026-11-11 (author): file stem (API-3).
- ~~Dev proxy direction?~~ Resolved 2026-11-11 (author): Vite proxies to the backend, with a dev-only allowed origin (API-13).
- (2026-11-18, audit SEC-41..47) `/api/events` is still global across profiles (API-9, REVIEW-QUEUE-10). It needs a per-profile filter before any multi-user or LAN mode (tied to SECURITY-9 real auth).
- (2026-11-18, audit SEC-62) The UI has no button for the beets-config trust routes yet.

## Tasks
- [x] app DB + migrations (and security middleware on the error envelope)
- [x] profile and workflow routes
- [x] run routes
- [x] SSE with replay
- [x] error envelope
- [x] static frontend serving + dev proxy
- [x] trust route
- [x] OpenAPI completeness test (and real `openapi.json` export, B-016)
