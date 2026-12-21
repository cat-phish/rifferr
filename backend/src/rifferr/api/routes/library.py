"""The library browser and manual edits (F-TAG-GRID).

Reads go to the profile's read-only worker, so they answer while a run imports
(WORKER-11). Edits become manual ChangeSets that the profile's worker applies
through the journal (TAG-GRID-8); their events go on the profile stream (TAG-GRID-9).
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Self, cast

from fastapi import APIRouter, Header, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, JsonValue, model_validator

from rifferr.api import sse
from rifferr.api.errors import ERROR_RESPONSES, ApiError, not_found
from rifferr.api.models import (
    DEFAULT_RUN_LIMIT,
    NO_UNDO_BODY,
    ChangesCreated,
    JobQueued,
    LibraryActionRunBody,
    LibraryBulkEditBody,
    LibraryCommandsTrustBody,
    LibraryConfigOut,
    LibraryPromoteBody,
    LibraryRemoveBody,
    ManualEdit,
    MoveWithStatus,
    PromoteTarget,
    PruneScanBody,
    RunCreated,
    SavedQueriesBody,
    UndoBody,
)
from rifferr.api.move_with import MoveWith, require_move_with, resolve_move_with
from rifferr.api.readonly import READ_ONLY_RESPONSES, ask
from rifferr.api.routes.runs import SSE_RESPONSE
from rifferr.api.routes.workflows import get_profile, workflow_source
from rifferr.api.state import ServerState, State
from rifferr.appdb import AppChangeSets, AppJournal, AppLanes
from rifferr.beets_config import enabled_plugins
from rifferr.core.ids import new_ulid
from rifferr.core.library import (
    DuplicateGroup,
    DuplicateScope,
    FieldValues,
    LibraryStats,
    PathDriftResult,
    PruneScanResult,
    ValueQuery,
)
from rifferr.core.profile import Profile, ProfileError, ProfileLoadError, SavedQuery
from rifferr.core.selection import Scope
from rifferr.engine.events import profile_stream
from rifferr.engine.manual import (
    LIBRARY_LIMIT,
    MANUAL_SOURCE,
    MAX_LIBRARY_LIMIT,
    CheckResult,
    LibraryPage,
    LibraryQuery,
    ManualChanges,
    manual_changesets,
)
from rifferr.profile_store import (
    ProfileChanged,
    list_profiles,
    load_profile,
    profile_dir,
    profile_file_hash,
)
from rifferr.settings import (
    SavedQueriesSection,
    SavedQueriesSettings,
    library_commands_hash,
    save_section,
)
from rifferr.worker.cleanup import watched_folders

router = APIRouter(prefix="/api/profiles/{profile}", tags=["library"])

QUERY_TIMEOUT = 30.0
"""Seconds a library query or check may take (TAG-GRID-2)."""


@router.get("/library", response_model=LibraryPage, responses=READ_ONLY_RESPONSES)
async def library(
    profile: str,
    state: State,
    query: Annotated[str, Query(description="beets query")] = "",
    scope: Annotated[Scope, Query()] = "album",
    limit: Annotated[int, Query(ge=1, le=MAX_LIBRARY_LIMIT)] = LIBRARY_LIMIT,
    offset: Annotated[int, Query(ge=0, description="Albums to skip (LIBRARY-HUB-2)")] = 0,
    album: Annotated[
        str | None, Query(max_length=200, description="Only this album, by its id")
    ] = None,
    include_items: Annotated[
        bool, Query(description="False skips loading album tracks until expanded (LIBRARY-HUB-2)")
    ] = True,
    include_art_hash: Annotated[
        bool, Query(description="False skips hashing cover files on disk (LIBRARY-HUB-2)")
    ] = True,
    client: Annotated[
        str | None, Query(max_length=100, description="A newer query from it cancels this one")
    ] = None,
    seq: Annotated[
        int | None,
        Query(ge=0, description="Increases with each query from this client; says which is newer"),
    ] = None,
) -> LibraryPage:
    """Albums or items matching a beets query; writes nothing (TAG-GRID-2, LIBRARY-HUB-2)."""
    get_profile(state, profile)
    request = LibraryQuery(
        query=query,
        scope=scope,
        limit=limit,
        offset=offset,
        album=album,
        include_items=include_items,
        include_art_hash=include_art_hash,
    )
    result = await ask(
        state,
        profile,
        "library.query",
        request.model_dump(mode="json"),
        timeout=QUERY_TIMEOUT,
        timeout_code="query_timeout",
        client=client,
        seq=seq,
    )
    return LibraryPage.model_validate(result)


async def _check(state: ServerState, profile: str, body: ManualChanges) -> CheckResult:
    result = await ask(
        state,
        profile,
        "changes.check",
        body.model_dump(mode="json"),
        timeout=QUERY_TIMEOUT,
        timeout_code="query_timeout",
    )
    return CheckResult.model_validate(result)


@router.post("/changes/check", response_model=CheckResult, responses=READ_ONLY_RESPONSES)
async def check_changes(profile: str, body: ManualChanges, state: State) -> CheckResult:
    """Coerce each value to its field's type and check the edits; changes nothing
    (TAG-GRID-7)."""
    get_profile(state, profile)
    return await _check(state, profile, body)


@router.post(
    "/changes", status_code=202, response_model=ChangesCreated, responses=READ_ONLY_RESPONSES
)
async def create_changes(profile: str, body: ManualChanges, state: State) -> ChangesCreated:
    """Turn edits into manual ChangeSets, one per album, and queue them to apply now
    (TAG-GRID-8). Checked again first: ``422 invalid_changes`` lists the problems."""
    get_profile(state, profile)
    return await queue_manual(state, profile, body)


async def queue_manual(state: ServerState, profile: str, body: ManualChanges) -> ChangesCreated:
    """Check ``body`` again, make its manual ChangeSets and queue the job applying them
    (TAG-GRID-8; also COVER-PICKER-14)."""
    checked = await _check(state, profile, body)
    if checked.problems:
        details = cast(JsonValue, [p.model_dump(mode="json") for p in checked.problems])
        raise ApiError(422, "invalid_changes", "some edits can't be applied", details)
    changesets = manual_changesets(
        ManualChanges(targets=checked.targets, rationale=body.rationale),
        make_id=new_ulid,
        profile=profile,
        now=lambda: datetime.now(UTC),
    )
    if not changesets:
        raise ApiError(400, "no_changes", "every edit sets the value the field already has")
    job_id, ahead = await state.supervisor.apply_manual(profile, changesets, by="local user")
    return ChangesCreated(changesets=[c.id for c in changesets], job_id=job_id, queued_behind=ahead)


@router.get("/changes", response_model=list[ManualEdit], responses=ERROR_RESPONSES)
async def recent_changes(
    profile: str, state: State, limit: Annotated[int, Query(ge=1, le=500)] = 50
) -> list[ManualEdit]:
    """The profile's manual ChangeSets from the grid, newest first (TAG-GRID-11)."""
    get_profile(state, profile)
    journal = AppJournal(state.db)
    out: list[ManualEdit] = []
    for stored in AppChangeSets(state.db).manual(profile, MANUAL_SOURCE.name, limit):
        entries = [e for e in journal.for_changeset(stored.changeset.id) if e.undo_of is None]
        applied = next((e for e in reversed(entries) if e.state == "applied"), None)
        out.append(
            ManualEdit(
                changeset=stored.changeset,
                state=stored.state,
                resolved_by=stored.resolved_by,
                journal_id=applied.id if applied is not None else None,
                undo_journal_id=applied.undone_by if applied is not None else None,
            )
        )
    return out


@router.post(
    "/journal/{entry_id}/undo", status_code=202, response_model=JobQueued, responses=ERROR_RESPONSES
)
async def undo_entry(
    profile: str, entry_id: str, state: State, body: UndoBody = NO_UNDO_BODY
) -> JobQueued:
    """Queue the undo of one journal entry (JOURNAL-4, -5). The result arrives as
    ``job.finished`` on the profile stream (TAG-GRID-11)."""
    get_profile(state, profile)
    entry = AppJournal(state.db).get(entry_id)
    if entry is None or entry.profile != profile:
        raise not_found(f"journal entry {entry_id} in profile '{profile}'")
    try:
        job_id = await state.supervisor.undo(entry_id=entry_id, by="local user", force=body.force)
    except ValueError as exc:
        raise ApiError(409, "not_undoable", str(exc)) from None
    return JobQueued(job_id=job_id)


@router.get(
    "/events",
    response_class=StreamingResponse,
    responses={**SSE_RESPONSE, 404: ERROR_RESPONSES[404]},
)
async def profile_events(
    profile: str,
    state: State,
    last_event_id: Annotated[str | None, Header()] = None,
) -> StreamingResponse:
    """Events of the profile's work without a run: ``changeset.*`` of manual ChangeSets
    and ``job.finished`` (TAG-GRID-9). Replays after ``Last-Event-ID`` (API-8); without
    it the stream starts with new events, since the profile's history never ends."""
    get_profile(state, profile)
    stream = profile_stream(profile)
    try:
        after = state.db.last_seq(stream) if last_event_id is None else int(last_event_id)
    except ValueError:
        raise ApiError(400, "bad_request", "Last-Event-ID must be an event seq") from None
    return StreamingResponse(
        sse.run_events(state, stream, max(after, 0)),
        media_type="text/event-stream",
        headers=sse.STREAM_HEADERS,
    )


# -- Library Hub (F-LIBRARY-HUB) ------------------------------------------------------

#: Built-in read-only plugin health checks: key -> (beets plugin name, beet subcommand).
PLUGIN_CHECKS: dict[str, tuple[str, str]] = {
    "missing": ("missing", "missing"),
    "bad": ("badfiles", "bad"),
    "check": ("check", "check"),
}


def _library_config(state: ServerState, p: Profile) -> LibraryConfigOut:
    cmds = list(p.ui.library_commands)
    sha = library_commands_hash(cmds) if cmds else ""
    trusted = (not cmds) or state.db.is_trusted(sha, p.name)
    return LibraryConfigOut(
        saved_queries=list(p.ui.saved_queries),
        library_commands=cmds,
        commands_sha256=sha,
        commands_trusted=trusted,
        protect_fields=list(p.changes.protect),
        move_with=_move_with_status(resolve_move_with(state, p)),
    )


def _move_with_status(found: MoveWith | None) -> MoveWithStatus | None:
    return None if found is None else MoveWithStatus(value=found.value, problem=found.problem)


async def _lookup(
    state: State, profile: str, kind: str, payload: dict[str, JsonValue]
) -> dict[str, JsonValue]:
    get_profile(state, profile)
    return await ask(
        state, profile, kind, payload, timeout=QUERY_TIMEOUT, timeout_code="query_timeout"
    )


@router.get("/library/values", responses=READ_ONLY_RESPONSES)
async def field_values(
    profile: str, state: State, query: Annotated[ValueQuery, Query()]
) -> FieldValues:
    """Matching rule labels in file order and library values in frequency order."""
    result = await _lookup(state, profile, "library.values", query.model_dump(mode="json"))
    return FieldValues.model_validate(result)


@router.get("/library/stats", response_model=LibraryStats, responses=READ_ONLY_RESPONSES)
async def library_stats(
    profile: str,
    state: State,
    recent_limit: Annotated[int, Query(ge=0, le=50)] = 15,
) -> LibraryStats:
    """Fast overview stats via SQL aggregates, zero disk I/O (LIBRARY-HUB-4)."""
    result = await _lookup(state, profile, "library.stats", {"recent_limit": recent_limit})
    return LibraryStats.model_validate(result)


@router.get("/library/config", response_model=LibraryConfigOut, responses=ERROR_RESPONSES)
async def get_library_config(profile: str, state: State) -> LibraryConfigOut:
    """Saved queries, custom commands with trust status, and protected fields (LIBRARY-HUB-11)."""
    return _library_config(state, get_profile(state, profile))


@router.put("/library/saved-queries", response_model=list[SavedQuery], responses=ERROR_RESPONSES)
async def put_saved_queries(profile: str, body: SavedQueriesBody, state: State) -> list[SavedQuery]:
    """Save ``ui.saved_queries`` in ``profile.yaml`` via ruamel.yaml round-trip
    (LIBRARY-HUB-11)."""
    get_profile(state, profile)
    names = [q.name for q in body.saved_queries]
    if len(set(names)) != len(names):
        raise ApiError(400, "bad_request", "saved query names must be unique")
    try:
        save_section(
            state.config_root,
            profile,
            SavedQueriesSection(),
            SavedQueriesSettings(saved_queries=body.saved_queries),
            profile_file_hash(state.config_root, profile),
        )
    except ProfileChanged:
        raise ApiError(409, "conflict", "profile.yaml changed while saving; try again") from None
    return list(get_profile(state, profile).ui.saved_queries)


@router.post("/library/commands/trust", response_model=LibraryConfigOut, responses=ERROR_RESPONSES)
async def trust_library_commands(
    profile: str, body: LibraryCommandsTrustBody, state: State
) -> LibraryConfigOut:
    """Trust ``ui.library_commands`` in this profile by content SHA-256 (LIBRARY-HUB-11)."""
    p = get_profile(state, profile)
    cfg = _library_config(state, p)
    if not cfg.library_commands:
        return cfg
    if cfg.commands_sha256 != body.sha256:
        raise ApiError(
            409,
            "hash_mismatch",
            "library_commands changed since it was reviewed; reload and review again",
        )
    state.db.trust(
        cfg.commands_sha256,
        str(profile_dir(state.config_root, profile) / "profile.yaml"),
        "api",
        profile,
    )
    return _library_config(state, p)


@router.get(
    "/library/duplicates", response_model=list[DuplicateGroup], responses=READ_ONLY_RESPONSES
)
async def library_duplicates(
    profile: str,
    state: State,
    by: Annotated[DuplicateScope, Query()] = "album",
    query: Annotated[str, Query(max_length=1000)] = "",
    limit: Annotated[int, Query(ge=1, le=500)] = 200,
) -> list[DuplicateGroup]:
    """Read-only duplicate scan (LIBRARY-HUB-5)."""
    result = await _lookup(
        state, profile, "library.duplicates", {"by": by, "query": query, "limit": limit}
    )
    raw = result.get("groups")
    groups = raw if isinstance(raw, list) else []
    return [DuplicateGroup.model_validate(g) for g in groups]


@router.get("/library/path-drift", response_model=PathDriftResult, responses=READ_ONLY_RESPONSES)
async def library_path_drift(
    profile: str,
    state: State,
    query: Annotated[str, Query(max_length=1000)] = "",
    limit: Annotated[int, Query(ge=1, le=500)] = 200,
) -> PathDriftResult:
    """Preview albums whose paths differ from configured path formats (LIBRARY-HUB-6), or
    from ``ui.move_with``'s folder rules when it is set (LIBRARY-HUB-24)."""
    p = get_profile(state, profile)
    payload: dict[str, JsonValue] = {"query": query, "limit": limit}
    move_with = require_move_with(state, p) if p.ui.move_with is not None else None
    if move_with is not None:
        payload["in_library_only"] = True
        payload["paths"] = move_with.settings.get("paths")
        payload["directory"] = move_with.directory
    result = PathDriftResult.model_validate(
        await ask(
            state,
            profile,
            "library.path_drift",
            payload,
            timeout=QUERY_TIMEOUT,
            timeout_code="query_timeout",
        )
    )
    if move_with is None:
        return result
    # Albums another run still holds are never moved from here either (LIBRARY-HUB-22).
    held = AppLanes(state.db).open_in_profile(profile)
    stay = [a for a in result.albums if a.id not in held]
    return result.model_copy(
        update={
            "albums": stay,
            "drifted": len(stay),
            "outside": [*result.outside, *(a for a in result.albums if a.id in held)],
        }
    )


@router.post("/library/prune-scan", response_model=PruneScanResult, responses=READ_ONLY_RESPONSES)
async def library_prune_scan(profile: str, body: PruneScanBody, state: State) -> PruneScanResult:
    """Scan for albums whose files are missing from disk, read-only (LIBRARY-HUB-7)."""
    result = await _lookup(state, profile, "library.prune_scan", {"query": body.query})
    return PruneScanResult.model_validate(result)


@router.post(
    "/library/remove", status_code=202, response_model=JobQueued, responses=ERROR_RESPONSES
)
async def library_remove(profile: str, body: LibraryRemoveBody, state: State) -> JobQueued:
    """Queue removal of albums from the library (LIBRARY-HUB-8)."""
    get_profile(state, profile)
    job_id = await state.supervisor.remove_albums(
        profile, body.album_ids, delete_files=body.delete_files, by="local user"
    )
    return JobQueued(job_id=job_id)


def _promote_targets(state: ServerState, source_profile: str) -> list[PromoteTarget]:
    """Other profiles' configured watched inbox folders (LIBRARY-HUB-9)."""
    out: list[PromoteTarget] = []
    seen: set[tuple[str, str]] = set()
    for name in list_profiles(state.config_root):
        if name == source_profile:
            continue
        try:
            other = load_profile(state.config_root, name)
        except (ProfileError, ProfileLoadError):
            continue
        for folder in watched_folders(other):
            resolved = str(folder)
            if (name, resolved) not in seen:
                seen.add((name, resolved))
                out.append(PromoteTarget(profile=name, folder=resolved))
    return out


@router.get(
    "/library/promote-targets", response_model=list[PromoteTarget], responses=ERROR_RESPONSES
)
async def promote_targets(profile: str, state: State) -> list[PromoteTarget]:
    """Other profiles and their watched inbox folders (LIBRARY-HUB-9)."""
    get_profile(state, profile)
    return _promote_targets(state, profile)


@router.post(
    "/library/promote", status_code=202, response_model=JobQueued, responses=ERROR_RESPONSES
)
async def library_promote(profile: str, body: LibraryPromoteBody, state: State) -> JobQueued:
    """Copy album folders into another profile's watched inbox (LIBRARY-HUB-9)."""
    get_profile(state, profile)
    if body.target_profile == profile:
        raise ApiError(400, "bad_request", "target_profile must be a different profile")
    allowed = {(t.profile, str(Path(t.folder).resolve())) for t in _promote_targets(state, profile)}
    wanted = (body.target_profile, str(Path(body.target_folder).resolve()))
    if wanted not in allowed:
        raise ApiError(
            400,
            "bad_request",
            f"target folder must be a watched inbox folder of profile '{body.target_profile}'",
        )
    job_id = await state.supervisor.promote_albums(
        profile,
        body.album_ids,
        target_profile=body.target_profile,
        target_folder=body.target_folder,
        remove_source=body.remove_source,
        by="local user",
    )
    return JobQueued(job_id=job_id)


def _select_step(
    query: str, scope: LibraryActionRunBody, fallback: int = DEFAULT_RUN_LIMIT
) -> dict[str, JsonValue]:
    params: dict[str, JsonValue] = {"query": query}
    if scope.all_:
        params["all"] = True
    else:
        params["limit"] = scope.limit or fallback
    return {"id": "select", "uses": "library.select", "with": params}


def _action_workflow(
    p: Profile, body: LibraryActionRunBody, state: ServerState
) -> tuple[str, str, bool]:
    """Build ``(yaml_source, workflow_label, trusted_override)`` for a library action
    (LIBRARY-HUB-10, -11)."""
    if "{{" in body.query or (body.path is not None and "{{" in body.path):
        raise ApiError(400, "bad_request", "library action parameters cannot contain {{ }}")
    kind = body.kind
    if kind == "adopt":
        step: dict[str, JsonValue] = {
            "id": "adopt",
            "uses": "beets.adopt",
            "with": {"path": body.path} if body.path else {},
        }
        return workflow_source("library-adopt", [step]), "library:adopt", False
    if kind == "move":
        move: dict[str, JsonValue] = {"id": "move", "uses": "library.move", "apply": "review"}
        if p.ui.move_with is not None:  # LIBRARY-HUB-24: the profile's real folder rules
            move["with"] = require_move_with(state, p).step_with()
        src = workflow_source("library-move", [_select_step(body.query, body), move])
        return src, "library:move", False
    if kind == "prune":
        src = workflow_source(
            "library-prune",
            [
                {
                    "id": "prune",
                    "uses": "library.prune",
                    "apply": "auto" if body.apply_auto else "review",
                    "with": {"query": body.query},
                }
            ],
        )
        return src, "library:prune", False
    if kind == "covers":
        q = body.query if body.query.strip() else "^artpath::."
        src = workflow_source(
            "library-covers",
            [
                _select_step(q, body),
                {"id": "covers", "uses": "covers.search", "with": {"choose": "review"}},
            ],
        )
        return src, "library:covers", False

    query = body.query
    args: list[str] | None = None
    limit = DEFAULT_RUN_LIMIT
    preview = False
    if kind == "replaygain":
        if not body.confirm:
            raise ApiError(400, "confirm_required", "replaygain requires confirm: true")
        query = body.query if body.query.strip() else "^rg_album_gain::."
        step_id = command = "replaygain"
        args = ["-a"]
    elif kind in ("beet_write", "beet_update"):
        step_id = command = "write" if kind == "beet_write" else "update"
        if not body.dry_run and not body.confirm:
            raise ApiError(400, "confirm_required", f"beet {command} requires confirm: true")
        args = ["-p"] if body.dry_run else []
        if kind == "beet_update" and body.no_move:
            args.append("-M")
        preview = body.dry_run
    elif kind == "beet_mbsync":
        if not body.confirm:
            raise ApiError(400, "confirm_required", "beet mbsync requires confirm: true")
        step_id = command = "mbsync"
    elif kind == "plugin_check":
        if body.plugin is None or body.plugin not in PLUGIN_CHECKS:
            raise ApiError(400, "bad_request", "choose one of: missing, bad, check")
        plugin_name, command = PLUGIN_CHECKS[body.plugin]
        if plugin_name not in enabled_plugins(p.beets.beetsdir):
            raise ApiError(
                409,
                "plugin_not_enabled",
                f"beets plugin '{plugin_name}' is not enabled in this profile's beets config",
            )
        step_id = command
    elif kind == "custom_command":
        if not body.command_name:
            raise ApiError(400, "bad_request", "command_name is required")
        cfg = _library_config(state, p)
        cmd = next((c for c in cfg.library_commands if c.name == body.command_name), None)
        if cmd is None:
            raise not_found(f"library command '{body.command_name}' in profile '{p.name}'")
        if not cfg.commands_trusted:
            raise ApiError(
                409,
                "untrusted_commands",
                "profile library_commands must be trusted before running",
            )
        if not cmd.read_only and not body.confirm:
            raise ApiError(400, "confirm_required", f"command '{cmd.name}' requires confirm: true")
        query = body.query if body.query.strip() else cmd.query
        limit = cmd.limit
        step_id, command, args = "command", cmd.command, cmd.args
    else:
        raise ApiError(400, "bad_request", f"unknown library action {kind!r}")

    name = f"library-{step_id}"
    label = f"library:{step_id}" + ("-preview" if preview else "")
    if kind == "plugin_check":
        name = f"library-check-{step_id}"
    if kind == "custom_command":
        name, label = "library-custom-command", f"library:{body.command_name}"
    params: dict[str, JsonValue] = {"command": command}
    if args is not None:
        params["args"] = list(args)
    src = workflow_source(
        name,
        [
            _select_step(query, body, limit),
            {"id": step_id, "uses": "beets.command", "with": params},
        ],
    )
    return src, label, True


@router.post(
    "/library/actions/run",
    status_code=202,
    response_model=RunCreated,
    responses=ERROR_RESPONSES,
)
async def run_library_action(profile: str, body: LibraryActionRunBody, state: State) -> RunCreated:
    """Start a tracked run for a library action (LIBRARY-HUB-10, -11)."""
    p = get_profile(state, profile)
    source, label, trusted = _action_workflow(p, body, state)
    run_id = await state.supervisor.submit_run(
        profile,
        source,
        source_name=label,
        workflow=label,
        trigger="manual",
        trusted_override=trusted,
    )
    return RunCreated(id=run_id)


def bulk_edit_source(
    body: LibraryBulkEditBody, move_with: MoveWith | None = None
) -> tuple[str, dict[str, str]]:
    """The run for a bulk Set/Delete field (LIBRARY-HUB-15): every match (or the given
    albums, LIBRARY-HUB-20), then one inline ``tags.script`` action, every change to review.
    Values travel as run-supplied vars, so the executor escapes them as literal text
    (SEC-22). With ``move_with``, a third step moves each accepted album's folder at once
    with that step's folder rules (LIBRARY-HUB-21)."""
    run_vars: dict[str, str] = {}
    action: dict[str, JsonValue]
    if body.set is not None:
        values: dict[str, JsonValue] = {}
        for field, value in body.set.items():
            refs: list[str] = []
            for v in [value] if isinstance(value, str) else value:
                name = f"v{len(run_vars)}"
                run_vars[name] = v
                refs.append(f"{{{{ vars.{name} }}}}")
            values[field] = refs[0] if isinstance(value, str) else list(refs)
        action = {"name": "bulk-set", "set": values}
    else:
        action = {"name": "bulk-delete", "delete": list(body.delete or [])}
    if body.scope == "item":
        # Only the tracks the query matches, not every track of a matching album.
        action["scope"] = "item"
        if body.query.strip():
            action["when"] = body.query
    select: dict[str, JsonValue] = {"query": body.query, "all": True}
    if body.album_ids is not None:
        select["album_ids"] = list(body.album_ids)
    steps: list[JsonValue] = [
        {"id": "select", "uses": "library.select", "with": select},
        {"id": "edit", "uses": "tags.script", "apply": "review", "with": {"actions": [action]}},
    ]
    if move_with is not None:
        steps.append(
            {
                "id": "move",
                "uses": "library.move",
                "apply": "auto",
                "with": {"mode": "move", **move_with.step_with()},
            }
        )
    source = workflow_source(
        "library-bulk-edit",
        steps,
        vars_={name: {} for name in run_vars},
        description=move_with.notice if move_with is not None else None,
    )
    return source, run_vars


@router.post(
    "/library/bulk-edit",
    status_code=202,
    response_model=RunCreated,
    responses=ERROR_RESPONSES,
)
async def library_bulk_edit(profile: str, body: LibraryBulkEditBody, state: State) -> RunCreated:
    """Set or delete fields on every album or item the Browse query matches (or on the given
    albums), as a run whose tag changes all go to review (LIBRARY-HUB-15, -20); with
    ``move``, accepted albums then move to match (LIBRARY-HUB-21)."""
    p = get_profile(state, profile)
    if "{{" in body.query:
        raise ApiError(400, "bad_request", "the query can't contain {{ }}")
    fields = list(body.set or {}) + list(body.delete or [])
    protected = sorted(set(fields) & set(p.changes.protect))
    if protected:
        raise ApiError(409, "protected_field", f"protected fields: {', '.join(protected)}")
    move_with = require_move_with(state, p) if body.move else None
    source, run_vars = bulk_edit_source(body, move_with)
    run_id = await state.supervisor.submit_run(
        profile,
        source,
        source_name="library:bulk-edit",
        run_vars=run_vars,
        workflow="library:bulk-edit",
        trigger="manual",
    )
    return RunCreated(id=run_id)


# -- known artist names (C-ALBUM-FACTS ALBUM-FACTS-7a) -----------------------------------


class ArtistNamesOut(BaseModel):
    """The profile's known artist names (ALBUM-FACTS-7), as the worker reads them."""

    model_config = ConfigDict(extra="forbid")

    file: str | None = Field(description="The rules file; null when none is configured")
    names: list[str]
    message: str | None = Field(default=None, description="What an add or remove changed")


class ArtistNameBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=500)


async def _names(state: State, profile: str, kind: str, name: str | None) -> ArtistNamesOut:
    get_profile(state, profile)
    result = await ask(
        state,
        profile,
        kind,
        {"name": name} if name is not None else {},
        timeout=QUERY_TIMEOUT,
        timeout_code="query_timeout",
    )
    return ArtistNamesOut.model_validate(result)


class VariantMemoryOut(BaseModel):
    """Remembered artist-variant decisions (F-ARTIST-VARIANTS ARTIST-VARIANTS-15)."""

    model_config = ConfigDict(extra="forbid")

    file: str | None = Field(description="The memory file; null when none is configured")
    different: list[list[str]] = Field(description="Pairs remembered as different artists")
    preferred: dict[str, str] = Field(description="Spelling key -> the spelling chosen")
    message: str | None = Field(default=None, description="What a forget changed")


class VariantForgetBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    different: list[str] | None = Field(default=None, min_length=2, max_length=2)
    preferred: str | None = Field(default=None, min_length=1, max_length=500)

    @model_validator(mode="after")
    def _one(self) -> Self:
        if (self.different is None) == (self.preferred is None):
            raise ValueError("give exactly one of different or preferred")
        return self


async def _variants(
    state: State, profile: str, kind: str, body: dict[str, JsonValue]
) -> VariantMemoryOut:
    get_profile(state, profile)
    result = await ask(
        state, profile, kind, body, timeout=QUERY_TIMEOUT, timeout_code="query_timeout"
    )
    return VariantMemoryOut.model_validate(result)


@router.get(
    "/artist-variants/memory", response_model=VariantMemoryOut, responses=READ_ONLY_RESPONSES
)
async def artist_variant_memory(profile: str, state: State) -> VariantMemoryOut:
    """Remembered artist-variant decisions (ARTIST-VARIANTS-15)."""
    return await _variants(state, profile, "variants.memory", {})


@router.delete(
    "/artist-variants/memory", response_model=VariantMemoryOut, responses=ERROR_RESPONSES
)
async def forget_artist_variant(
    profile: str, body: VariantForgetBody, state: State
) -> VariantMemoryOut:
    """Forget a different pair or a preferred spelling; changes no album
    (ARTIST-VARIANTS-15)."""
    return await _variants(state, profile, "variants.forget", body.model_dump(exclude_none=True))


@router.get("/artist-names", response_model=ArtistNamesOut, responses=READ_ONLY_RESPONSES)
async def list_artist_names(profile: str, state: State) -> ArtistNamesOut:
    """Names known to be one artist (ALBUM-FACTS-7a)."""
    return await _names(state, profile, "names.list", None)


@router.post("/artist-names", response_model=ArtistNamesOut, responses=ERROR_RESPONSES)
async def add_artist_name(profile: str, body: ArtistNameBody, state: State) -> ArtistNamesOut:
    """Remember a name as one artist; changes no album (ALBUM-FACTS-7a)."""
    return await _names(state, profile, "names.add", body.name)


@router.delete("/artist-names", response_model=ArtistNamesOut, responses=ERROR_RESPONSES)
async def remove_artist_name(profile: str, body: ArtistNameBody, state: State) -> ArtistNamesOut:
    """Forget a name, ignoring case and outer spaces; changes no album, later runs ask
    about it again (ALBUM-FACTS-7a)."""
    return await _names(state, profile, "names.remove", body.name)
