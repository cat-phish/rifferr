# F-WORKER: Worker process per profile and server ↔ worker channel
Status: Implemented
Milestone: M0

## Context
beets' configuration and plugin registry are process-wide singletons, so each
active profile runs in its own worker process; the API server never touches
beets (architecture §8, AGENTS.md layout). The server and workers share a
job/command table in the app DB plus a local IPC channel for events and
(from M2) interactive import decisions.

The app DB arrives here in minimal form (jobs and events, SQLite via the Python
standard library); F-API extends it.


M1 additions (WORKER-11) are specified in [S-TAGSCRIPT](../steps/S-TAGSCRIPT.md) (approved 2026-11-11) and implemented with it.
## Behavior
- WORKER-1: The API server MUST start at most one worker process per profile, on demand when a run for that profile starts, as `<server's own Python> -m rifferr.worker --profile <name>`, and MUST NOT import beets itself.
- WORKER-2: A worker MUST load exactly one profile and one backend, and refuse commands for any other profile.
- WORKER-3: Run requests MUST be written to the app DB job table first; the worker MUST pick them up from the table so a request survives a worker crash or restart. The app DB MUST be a SQLite file in Rifferr's data directory, accessed only through the standard library `sqlite3` module.
- WORKER-4: Events from the worker MUST reach the server over the IPC channel and be persisted by the server (EventSink) before fan-out to SSE subscribers.
- WORKER-5: Cancel requests MUST travel server → worker and be honored per RUN-8.
- WORKER-6: If a worker exits unexpectedly, the server MUST mark its running run `failed` with reason `worker_crashed`, emit `run.finished`, and start a fresh worker for the next request.
- WORKER-7: A worker with no active run for the profile's `worker.idle_timeout` (seconds, default 600) MUST exit cleanly. `idle_timeout: null` MUST keep the worker running until server shutdown.
- WORKER-8: On server shutdown, workers MUST receive a stop request, interrupt their current run (WORKER-14), and exit; the server waits up to 20 seconds (the image's documented stop timeout is 30), then sends SIGKILL to the worker's process group, so commands started by its steps die with it. (Before 2026-12-01 the run was cancelled; changed for PACKAGING-10, author's choice.)
- WORKER-9: The IPC channel MUST be the worker's inherited stdin (server → worker) and stdout (worker → server), carrying one JSON message per line. Nothing else may be written to the worker's stdout; its stderr goes to the server log. No socket or TCP port is opened. At start the worker moves the command pipe off fd 0 to a private fd and points fd 0 at `/dev/null`, so a step or beets plugin that reads stdin gets EOF and fails, never waiting or reading a command (B-074, author 2026-11-29).
- WORKER-10: A worker MUST send a heartbeat every 5 seconds from a thread independent of step execution. The server MUST treat a worker silent for 30 seconds as hung, kill its process group, and handle it as in WORKER-6 with reason `worker_hung`.
- WORKER-11: The server MAY start a second worker per profile in read-only mode (`-m rifferr.worker --profile P --read-only`) for preview and query jobs. It opens the backend read-only (BACKEND-13), accepts no run, apply or undo jobs, takes requests over the same IPC channel (WORKER-9), and follows the same idle timeout, heartbeat and shutdown rules. Its jobs are not stored in the job table: they are short-lived and lost on a crash, and the request fails with `503 preview_unavailable` (added for S-TAGSCRIPT).
  Amended 2026-12-21 by F-FIELD-SUGGEST. The read-only worker handles `library.values`
  through the backend and loads matching choice labels from its own profile.
  Lookups run in the bounded lane for library scans, even during an import.
- WORKER-12: Worker stderr and error messages MUST be logged with control characters (except tab) escaped as `\xNN`.
- WORKER-13: A worker for a profile whose beets config runs code and is not trusted MUST fail to start (BEETS-IMPORT-18); the error names the keys and `rifferr trust-config PROFILE`.
- WORKER-14: Interrupting a run MUST let its current step finish and then stop before the next step, leaving the run unfinished: lanes keep their state and positions, the job goes back to `queued` with the next step as the point to resume at, and the worker emits `run.interrupted` (`at`: that step id). Resumed, the run continues at that step (a run-level step too, before any lane exists); no step runs twice. A step that doesn't finish within the stop grace is killed with the worker, and the run fails at the next start (WORKER-15).
- WORKER-15: At start, the server MUST (a) fail every run job still `running` (left by a server that stopped without a clean shutdown: power loss, SIGKILL) as WORKER-6 does, with reason `server_stopped`, so its lanes can be retried (F-LANE-RETRY), and (b) start a worker for each profile that has queued jobs, so runs interrupted by the last shutdown resume and queued requests run without waiting for a new one.
- WORKER-16: A worker MUST claim queued jobs of a profile in this order: `undo` and `reopen` first (UNDO-STEP-10), then every other non-run job (review decisions, choice and cover applies, import decisions, retries), then `run` jobs; oldest first within each tier. A run resumed by one decision therefore waits until the other queued decisions have been applied, so it resumes once instead of once per decision.

## Interfaces
```python
class WorkerCommand(BaseModel):          # server -> worker
    kind: Literal["start_run", "cancel_run", "stop"]
    run_id: str | None = None

class WorkerMessage(BaseModel):          # worker -> server
    kind: Literal["event", "ready", "heartbeat"]
    event: Event | None = None
```
Job table (app DB): `jobs(id, profile, kind, run_id, state, created_at, claimed_at)`.

Profile setting (extends C-PROFILE's `profile.yaml`):
```yaml
worker:
  idle_timeout: 600        # seconds; null = stay up until server shutdown
```

As implemented:
- `rifferr.appdb`: `AppDB` (SQLite, WAL, file mode 0600) with `jobs` and `events` tables, and
  `SqliteEventSink`. Jobs also store `payload` (workflow **text**, source name, run vars,
  `trusted`), `error` and `finished_at`. The worker runs the stored text, so it runs exactly
  what the server checked. Job states: queued, running, succeeded, failed, cancelled.
- App DB location: `RIFFERR_DATA_DIR`, else `RIFFERR_CONFIG_DIR` (Docker `/config`), else
  `$XDG_DATA_HOME/rifferr`, else `~/.local/share/rifferr`; file `rifferr.db`.
- `rifferr.worker.protocol`: `WorkerCommand` carries `profile`; `WorkerMessage` adds
  `kind: "error"` with `message`. `start_run` only wakes the worker; it claims jobs itself.
- `rifferr.worker.process`: `Worker` (testable in-process) and `main()` for
  `python -m rifferr.worker --profile <name> [--db <path>]`. Startup failures (missing
  profile, backend not installed) are reported as an `error` message and exit status 2.
- `rifferr.worker.supervisor.WorkerSupervisor(db, sink, command=, hung_after=30,
  stop_grace=10)`: `submit_run`, `cancel`, `subscribe`, `shutdown`. Workers run in their own
  process group.
- `run.finished` written by the server carries `reason`: `worker_crashed`, `worker_hung`,
  `server_shutdown` (killed after the stop grace), or `worker_failed_to_start`. A worker that
  fails before `ready` fails the profile's queued jobs too, instead of restarting in a loop.
- A stop leaves queued jobs queued for the next worker.
- Since F-SECURITY, `submit_run` decides `trusted` itself from the app DB trust store.

## Examples
Start run → server inserts job, spawns `python -m rifferr.worker --profile main`,
worker claims job, streams `run.*` events; server persists them and pushes them
to SSE. `kill -9` on the worker → run shows `failed: worker_crashed`.

## Extensibility
None; internal mechanism. The message models are internal, not published schemas.

## Security & safety
- WORKER-9 keeps the channel off the network: only the parent process holds the pipes.
- Workers inherit the server's environment so `env:` secrets can be resolved at point of use (PROFILE-5); commands started by steps see those values only when the step lists them (SHELL-4).

## Non-goals
- Interactive import decision round-trips (F-IMPORT-UI, M2).
- Multiple concurrent runs per profile (F-TRIGGERS, M2).
- Workers surviving a server restart (would need a socket instead of pipes).
- Notifications about worker crashes, hangs or idle exits (B-019, with S-NOTIFY in M2).
- App DB schema migrations beyond creating the jobs and events tables (F-API).

## Open questions
- ~~IPC mechanism (B-009)?~~ Resolved 2026-11-11 (author): inherited pipes, JSON lines (WORKER-9).
- ~~Idle exit?~~ Resolved 2026-11-11 (author): a per-profile user option, default 600 s, `null` disables it (WORKER-7). Notifications idea → B-019.
- ~~Heartbeat?~~ Resolved 2026-11-11 (author): every 5 s, hung after 30 s (WORKER-10).

## Tasks
- [x] worker entrypoint
- [x] job table + claim logic
- [x] IPC channel
- [x] crash and hang detection and recovery
- [x] `worker.idle_timeout` profile setting (C-PROFILE extension)
- [x] idle exit + shutdown
