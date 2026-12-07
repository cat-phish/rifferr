"""Tag-script files and live preview (API-18, TAGSCRIPT-20, -21)."""

from __future__ import annotations

import json
import re
from pathlib import Path

from fastapi import APIRouter

from rifferr.api.errors import ERROR_RESPONSES, ApiError, not_found
from rifferr.api.models import (
    DEFAULT_RUN_LIMIT,
    RunCreated,
    ScriptDetail,
    ScriptError,
    ScriptLibraryRun,
    ScriptLibrarySwitch,
    ScriptSave,
    ScriptSummary,
)
from rifferr.api.readonly import READ_ONLY_RESPONSES, STATUS, ask
from rifferr.api.routes.workflows import get_profile
from rifferr.api.state import State
from rifferr.core.profile import ScriptSettings
from rifferr.profile_store import ProfileChanged, profile_dir, profile_file_hash
from rifferr.script_store import (
    SCRIPTS_DIR,
    ScriptHashMismatch,
    ScriptPathError,
    read_script,
    save_script,
    script_files,
)
from rifferr.tagscript.loader import parse_script
from rifferr.tagscript.preview import TIMEOUT, PreviewRequest, PreviewResponse

router = APIRouter(prefix="/api/profiles/{profile}", tags=["scripts"])


def _folder(state: State, profile: str) -> Path:
    get_profile(state, profile)  # 404 / 422 for unknown or broken profiles
    return profile_dir(state.config_root, profile)


def _path_error(exc: ScriptPathError) -> ApiError:
    return ApiError(STATUS.get(exc.code, 400), exc.code, str(exc))


def _errors(text: str, name: str) -> list[ScriptError]:
    _, errors = parse_script(text, name)
    return [
        ScriptError(path=e.path, message=e.message, line=e.line, column=e.column) for e in errors
    ]


def _detail(name: str, file: Path, text: str, sha256: str, on: bool = False) -> ScriptDetail:
    errors = _errors(text, file.name)
    return ScriptDetail(
        name=name,
        file=file.name,
        sha256=sha256,
        valid=not errors,
        errors=errors,
        text=text,
        run_on_library=on,
    )


def _enabled(state: State, profile: str) -> set[str]:
    return set(get_profile(state, profile).scripts.run_on_library)


@router.get("/scripts", response_model=list[ScriptSummary], responses=ERROR_RESPONSES)
async def list_scripts(profile: str, state: State) -> list[ScriptSummary]:
    """Script files with their hash and validity (API-18)."""
    folder = _folder(state, profile)
    enabled = _enabled(state, profile)
    out: list[ScriptSummary] = []
    for name, files in script_files(folder).items():
        if len(files) > 1:
            names = ", ".join(f.name for f in files)
            error = ScriptError(path="", message=f"ambiguous: {names}")
            out.append(ScriptSummary(name=name, file=names, sha256="", valid=False, errors=[error]))
            continue
        try:
            found = read_script(folder, name)
        except ScriptPathError as exc:
            error = ScriptError(path="", message=str(exc))
            out.append(
                ScriptSummary(name=name, file=files[0].name, sha256="", valid=False, errors=[error])
            )
            continue
        if found is not None:
            d = _detail(name, found.path, found.text, found.sha256, name in enabled)
            out.append(ScriptSummary.model_validate(d.model_dump(exclude={"text"})))
    return out


@router.get("/scripts/{name}", response_model=ScriptDetail, responses=ERROR_RESPONSES)
async def get_script(profile: str, name: str, state: State) -> ScriptDetail:
    folder = _folder(state, profile)
    try:
        found = read_script(folder, name)
    except ScriptPathError as exc:
        raise _path_error(exc) from None
    if found is None:
        raise not_found(f"script '{name}' in profile '{profile}'")
    return _detail(name, found.path, found.text, found.sha256, name in _enabled(state, profile))


MAX_SCRIPT_BYTES = 1_048_576  # 1 MiB


@router.put("/scripts/{name}", response_model=ScriptDetail, responses=ERROR_RESPONSES)
async def put_script(profile: str, name: str, body: ScriptSave, state: State) -> ScriptDetail:
    """Save the text as typed; with ``sha256``, only if the file is unchanged (API-18)."""
    if len(body.text.encode("utf-8", errors="replace")) > MAX_SCRIPT_BYTES:
        raise ApiError(413, "too_large", "a script file may be at most 1 MiB")
    folder = _folder(state, profile)
    try:
        saved = save_script(folder, name, body.text, body.sha256)
    except ScriptPathError as exc:
        raise _path_error(exc) from None
    except ScriptHashMismatch:
        raise ApiError(
            409, "hash_mismatch", f"script '{name}' changed since it was loaded; reload it"
        ) from None
    return _detail(name, saved.path, saved.text, saved.sha256, name in _enabled(state, profile))


@router.put(
    "/scripts/{name}/run-on-library", response_model=ScriptDetail, responses=ERROR_RESPONSES
)
async def switch_run_on_library(
    profile: str, name: str, body: ScriptLibrarySwitch, state: State
) -> ScriptDetail:
    """Switch "Run on library" on or off for one script (IN-PLACE-10), in profile.yaml."""
    from rifferr.settings import ScriptsSection, save_section

    detail = await get_script(profile, name, state)
    names = [n for n in get_profile(state, profile).scripts.run_on_library if n != name]
    if body.enabled:
        names.append(name)
    try:
        save_section(
            state.config_root,
            profile,
            ScriptsSection(),
            ScriptSettings(run_on_library=sorted(names)),
            profile_file_hash(state.config_root, profile),
        )
    except ProfileChanged:
        raise ApiError(409, "conflict", "profile.yaml changed while saving; try again") from None
    return detail.model_copy(update={"run_on_library": body.enabled})


def library_run_source(script: str, query: str, limit: int | None) -> str:
    """The workflow a "Run on library" run executes: select, then the script, every change
    to review (IN-PLACE-10). JSON strings are valid YAML, so no value can break out."""
    flow = re.sub(r"[^A-Za-z0-9_-]+", "-", script).strip("-") or "script"
    take = "all: true" if limit is None else f"limit: {limit}"  # None: every match
    return (
        f"name: script-{flow}\n"
        "steps:\n"
        "  - id: select\n"
        "    uses: library.select\n"
        f"    with: {{query: {json.dumps(query)}, {take}}}\n"
        "  - id: script\n"
        "    uses: tags.script\n"
        "    apply: review\n"
        f"    with: {{script: {json.dumps(script)}}}\n"
    )


@router.post(
    "/scripts/{name}/run-on-library",
    status_code=202,
    response_model=RunCreated,
    responses=ERROR_RESPONSES,
)
async def run_on_library(
    profile: str, name: str, body: ScriptLibraryRun, state: State
) -> RunCreated:
    """Start an in-place run of one script on library albums (IN-PLACE-10)."""
    folder = _folder(state, profile)
    detail = await get_script(profile, name, state)
    if not detail.run_on_library:
        raise ApiError(409, "not_enabled", f"script '{name}' isn't switched on for Run on library")
    if not detail.valid:
        raise ApiError(422, "validation_failed", f"script '{name}' has errors")
    if "{{" in body.query:
        raise ApiError(400, "bad_request", "the query can't contain {{ }}")
    found = read_script(folder, name)
    assert found is not None
    relative = found.path.relative_to(folder / SCRIPTS_DIR).as_posix()
    run_id = await state.supervisor.submit_run(
        profile,
        library_run_source(
            relative, body.query, None if body.all_ else body.limit or DEFAULT_RUN_LIMIT
        ),
        source_name=f"script:{name}",
        workflow=f"script:{name}",
        trigger="manual",
    )
    return RunCreated(id=run_id)


@router.post("/tagscript/preview", response_model=PreviewResponse, responses=READ_ONLY_RESPONSES)
async def preview_script(profile: str, body: PreviewRequest, state: State) -> PreviewResponse:
    """Evaluate a script against a query in the read-only worker (TAGSCRIPT-20, -21).

    Nothing is proposed, written or stored.
    """
    _folder(state, profile)
    result = await ask(
        state,
        profile,
        "tagscript.preview",
        body.model_dump(mode="json", exclude_none=True),
        timeout=TIMEOUT,
        timeout_code="preview_timeout",
        client=body.client,
        seq=body.seq,
    )
    return PreviewResponse.model_validate(result)
