"""The Rules page (F-CHOICE-MEMORY CHOICE-MEMORY-8b, -8c): the data files a profile's
workflows use, and the editor for ``remember`` files.

Files are found from the workflows' ``tags.choose`` steps; nothing here knows about genres
or album artists. The known artist names have their own routes (ALBUM-FACTS-7a); this
module only says which steps use them.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Query
from pydantic import Field

from rifferr.api.errors import ERROR_RESPONSES, ApiError
from rifferr.api.models import _Model  # pyright: ignore[reportPrivateUsage]
from rifferr.api.readonly import READ_ONLY_RESPONSES
from rifferr.api.routes.workflows import get_profile, workflow_files
from rifferr.api.state import ServerState, State
from rifferr.choice_memory import Counts, load_memory, replace_memory
from rifferr.choice_rules import RulesError, resolve_rules
from rifferr.core.workflow.errors import WorkflowLoadError
from rifferr.core.workflow.loader import load_workflow
from rifferr.profile_store import profile_dir

router = APIRouter(prefix="/api/profiles/{profile}/rules", tags=["rules"])

CHOOSE = "tags.choose"

RulesKind = Literal["rules", "remember"]


class RulesFileUse(_Model):
    kind: RulesKind = Field(description="`rules`/`options_from`, or a `remember` file")
    file: str = Field(description="Path under the profile's rules/ folder")
    used_by: list[str] = Field(description="`<workflow> / <step id>` for each step naming it")
    exists: bool


class RulesFilesOut(_Model):
    files: list[RulesFileUse]
    artist_names_used_by: list[str] = Field(
        description="Steps with `known_name` set, which write the known artist names"
    )


class RememberOut(_Model):
    file: str
    sha256: str | None = Field(description="Of the file as read; null when it doesn't exist")
    remembered: dict[str, dict[str, int]] = Field(
        description="value -> label -> count, in file order (last = chosen most recently)"
    )


class RememberBody(_Model):
    sha256: str | None = Field(max_length=64, description="From the GET this edit started from")
    remembered: dict[
        str, Annotated[dict[str, Annotated[int, Field(ge=0)]], Field(max_length=100)]
    ] = Field(max_length=100_000)


def _steps(state: ServerState, profile: str) -> list[tuple[str, str, dict[str, Any]]]:
    """(workflow, step id, with) of every ``tags.choose`` step in the profile's workflows
    that loads; one that doesn't load is left out."""
    out: list[tuple[str, str, dict[str, Any]]] = []
    for name, paths in workflow_files(state, profile).items():
        for path in paths:
            try:
                wf, _ = load_workflow(path.read_text(encoding="utf-8"), str(path))
            except (OSError, WorkflowLoadError):
                continue
            out += [(name, s.id, s.with_) for s in wf.steps if s.uses == CHOOSE]
    return out


def _uses(state: ServerState, profile: str) -> RulesFilesOut:
    base = profile_dir(state.config_root, profile)
    found: dict[tuple[RulesKind, str], list[str]] = {}
    names: list[str] = []
    for workflow, step, params in _steps(state, profile):
        who = f"{workflow} / {step}"
        for key in ("rules", "options_from"):
            if isinstance(params.get(key), str):
                found.setdefault(("rules", params[key]), []).append(who)
        remember = params.get("remember")
        if isinstance(remember, dict) and isinstance(remember.get("file"), str):  # pyright: ignore[reportUnknownMemberType]
            found.setdefault(("remember", str(remember["file"])), []).append(who)  # pyright: ignore[reportUnknownArgumentType]
        if params.get("known_name") is not None:
            names.append(who)
    files: list[RulesFileUse] = []
    for (kind, file), used_by in found.items():
        try:
            exists = resolve_rules(base, file, must_exist=False).is_file()
        except RulesError:
            continue  # a path outside rules/ is the workflow's error, not a file to show
        files.append(RulesFileUse(kind=kind, file=file, used_by=used_by, exists=exists))
    files.sort(key=lambda f: (f.kind, f.file))
    return RulesFilesOut(files=files, artist_names_used_by=names)


@router.get("", response_model=RulesFilesOut, responses=READ_ONLY_RESPONSES)
async def list_rules(profile: str, state: State) -> RulesFilesOut:
    """The rules and remember files the profile's workflows name (CHOICE-MEMORY-8b)."""
    get_profile(state, profile)
    return _uses(state, profile)


def _remember_path(state: ServerState, profile: str, file: str) -> Path:
    get_profile(state, profile)
    if not any(f.kind == "remember" and f.file == file for f in _uses(state, profile).files):
        raise ApiError(404, "not_found", f"no step remembers into {file!r}")
    try:
        return resolve_rules(profile_dir(state.config_root, profile), file, must_exist=False)
    except RulesError as exc:
        raise ApiError(400, "bad_request", str(exc)) from None


def _read(state: ServerState, profile: str, file: str) -> RememberOut:
    path = _remember_path(state, profile, file)
    if not path.is_file():
        return RememberOut(file=file, sha256=None, remembered={})
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    try:
        memory = load_memory(path)
    except RulesError as exc:
        raise ApiError(422, "validation_failed", str(exc)) from None
    return RememberOut(file=file, sha256=digest, remembered=memory)


@router.get("/remember", response_model=RememberOut, responses=ERROR_RESPONSES)
async def get_remember(profile: str, file: Annotated[str, Query()], state: State) -> RememberOut:
    """A remember file's values, labels and counts (CHOICE-MEMORY-8c)."""
    return _read(state, profile, file)


@router.put("/remember", response_model=RememberOut, responses=ERROR_RESPONSES)
async def put_remember(
    profile: str, file: Annotated[str, Query()], body: RememberBody, state: State
) -> RememberOut:
    """Replace a remember file's entries (CHOICE-MEMORY-8c): change a label or a count, or
    remove an entry. 409 when the file changed since it was read (a decision counted
    meanwhile), so a count is never lost."""
    current = _read(state, profile, file)
    if current.sha256 != body.sha256:
        raise ApiError(409, "changed", f"{file} changed since it was shown; reload it")
    memory: dict[str, Counts] = {}
    for value, counts in body.remembered.items():
        value = value.strip()
        merged = memory.setdefault(value, {})
        for label, n in counts.items():
            label = label.strip()
            if value and label:
                merged[label] = merged.get(label, 0) + n
    path = _remember_path(state, profile, file)
    try:
        replace_memory(path, {v: c for v, c in memory.items() if v})
    except RulesError as exc:
        raise ApiError(422, "validation_failed", str(exc)) from None
    return _read(state, profile, file)
