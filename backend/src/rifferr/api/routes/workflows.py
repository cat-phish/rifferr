from __future__ import annotations

import os
from dataclasses import dataclass, field
from io import StringIO
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Query
from pydantic import JsonValue
from ruamel.yaml import YAML

from rifferr.api.errors import ERROR_RESPONSES, ApiError, not_found
from rifferr.api.models import (
    CalledWorkflow,
    SafetyFinding,
    TrustRequest,
    TrustResult,
    ValidateResult,
    VarInfo,
    WorkflowCheck,
    WorkflowDetail,
    WorkflowError,
    WorkflowSave,
    WorkflowStepInfo,
    WorkflowSummary,
)
from rifferr.api.state import ServerState, State, publish_profile_event
from rifferr.appdb_reviews import AppWorkflowReviews
from rifferr.beets_config import enabled_plugins
from rifferr.core.profile import Profile, ProfileError, ProfileLoadError, env_backed_vars
from rifferr.core.workflow import (
    WORKFLOW_SUFFIXES,
    Calls,
    StepSpec,
    ValidationError,
    Workflow,
    WorkflowLoadError,
    expand,
    load_workflow,
    safety_report,
    validate,
)
from rifferr.core.workflow.yamldoc import YamlSyntaxError
from rifferr.core.workflow.yamldoc import parse as parse_yaml
from rifferr.engine.policy import may_wait
from rifferr.profile_store import WORKFLOWS_DIR, atomic_write, load_profile, profile_dir
from rifferr.review_inputs import review_inputs
from rifferr.trust import WorkflowFileError, read_workflow_file, workflow_hash
from rifferr.workflow_calls import called_trust, read_calls
from rifferr.workflow_warnings import workflow_warnings

router = APIRouter(prefix="/api/workflows", tags=["workflows"])

MAX_WORKFLOW_BYTES = 1024 * 1024
"""WORKFLOW-EDIT-5: the largest file the editor may write."""


@dataclass
class Checked:
    name: str
    path: Path
    text: str
    sha256: str
    workflow: Workflow | None
    errors: list[ValidationError]
    vars: list[VarInfo] = field(default_factory=list[VarInfo])
    missing_vars: list[str] = field(default_factory=list[str])
    calls: Calls | None = None
    """The files it calls, read with it (S-SUBWORKFLOW)."""
    profile: str = ""
    """The profile it was read from: trust is per profile (SEC-63)."""

    def called(self, state: ServerState) -> list[CalledWorkflow]:
        return [
            CalledWorkflow(path=c.path, sha256=c.sha256, trusted=c.trusted, yaml=c.text)
            for c in called_trust(state.db, self.calls, self.profile)
        ]

    def trusted(self, state: ServerState) -> bool:
        """The run would be trusted: this file and every file it calls (SUBWORKFLOW-13)."""
        if not self.sha256 or not state.db.is_trusted(self.sha256, self.profile):
            return False
        return all(c.trusted for c in called_trust(state.db, self.calls, self.profile))


def workflow_source(
    name: str, steps: list[JsonValue], *, vars_: dict[str, JsonValue] | None = None
) -> str:
    """YAML for a workflow the app builds itself. The dumper quotes, so no value can break out."""
    doc: dict[str, JsonValue] = {"name": name, "steps": steps}
    if vars_:
        doc["vars"] = vars_
    out = StringIO()
    YAML().dump(doc, out)
    return out.getvalue()


def get_profile(state: ServerState, name: str) -> Profile:
    try:
        return load_profile(state.config_root, name)
    except ProfileError as exc:
        raise ApiError(404, "not_found", str(exc)) from None
    except ProfileLoadError as exc:
        raise ApiError(422, "validation_failed", f"profile '{name}' is invalid: {exc}") from None


_MAX_NAME_LEN = 128


def workflow_files(state: ServerState, profile: str) -> dict[str, list[Path]]:
    folder = profile_dir(state.config_root, profile) / WORKFLOWS_DIR
    files: dict[str, list[Path]] = {}
    if folder.is_dir():
        real_folder = Path(os.path.realpath(folder))
        for f in sorted(folder.iterdir()):
            if f.suffix not in WORKFLOW_SUFFIXES or f.is_symlink():
                continue
            real = Path(os.path.realpath(f))
            if real.is_relative_to(real_folder) and f.is_file():
                files.setdefault(f.stem, []).append(f)
    return files


def check_name(name: str) -> None:
    if (
        not name
        or len(name) > _MAX_NAME_LEN
        or "/" in name
        or "\\" in name
        or ".." in name
        or name.startswith(".")
        or any(ord(c) < 32 or ord(c) == 127 for c in name)
    ):
        raise ApiError(400, "invalid_workflow_name", f"invalid workflow name {name!r}")


def find_workflow(state: ServerState, profile: str, name: str) -> Path:
    """Resolve a workflow by file stem (API-3)."""
    check_name(name)
    matches = workflow_files(state, profile).get(name, [])
    if not matches:
        raise not_found(f"workflow '{name}' in profile '{profile}'")
    if len(matches) > 1:
        names = ", ".join(p.name for p in matches)
        raise ApiError(409, "ambiguous_workflow_name", f"'{name}' matches {names}")
    return matches[0]


ENV_PLACEHOLDER = "(set by the profile)"


def _env_backed(state: ServerState, profile: Profile) -> set[str]:
    """SEC-47: vars filled from the environment are never echoed (they may hold secrets)."""
    try:
        doc = parse_yaml(
            (profile_dir(state.config_root, profile.name) / "profile.yaml").read_text("utf-8"), ""
        )
        raw: Any = doc.plain()
        vars_ = raw.get("vars") if isinstance(raw, dict) else None
    except (OSError, YamlSyntaxError):
        return set(profile.vars)  # cannot tell: hide all
    if not isinstance(vars_, dict):
        return set()
    return env_backed_vars({str(k): str(v) for k, v in vars_.items()})


def check(
    state: ServerState,
    profile: Profile,
    name: str,
    path: Path,
    run_vars: dict[str, str],
    *,
    for_start: bool = False,
    hidden: set[str] | None = None,
) -> Checked:
    """Load and validate without backend capabilities: the server never loads beets.

    Unless ``for_start``, vars that are supplied at start (no default, not set by the
    profile) are reported as ``missing_vars`` instead of errors (API-16).
    """
    try:
        text, sha = read_workflow_file(path)
    except WorkflowFileError as exc:
        err = [ValidationError(str(path), "", str(exc))]
        return Checked(name, path, "", "", None, err, profile=profile.name)
    return check_text(
        state, profile, name, path, text, sha, run_vars, for_start=for_start, hidden=hidden
    )


def check_text(
    state: ServerState,
    profile: Profile,
    name: str,
    path: Path,
    text: str,
    sha: str,
    run_vars: dict[str, str],
    *,
    for_start: bool = False,
    hidden: set[str] | None = None,
) -> Checked:
    """``check`` on text that may not be on disk yet (WORKFLOW-EDIT-8). ``path`` is where
    the file is or would be, for messages and for resolving called workflows."""
    pn = profile.name
    try:
        wf, doc = load_workflow(text, str(path))
    except WorkflowLoadError as exc:
        return Checked(name, path, text, sha, None, list(exc.errors), profile=pn)
    known = {**profile.vars, **run_vars}
    if hidden is None:
        hidden = _env_backed(state, profile)
    infos = [
        VarInfo(
            name=n,
            default=d.default,
            description=d.description,
            profile_value=ENV_PLACEHOLDER if n in hidden else profile.vars.get(n),
        )
        for n, d in wf.vars.items()
    ]
    missing = [n for n, d in wf.vars.items() if d.default is None and n not in known]
    if not for_start:
        known |= dict.fromkeys(missing, "")  # placeholders: supplied at start
    calls = read_calls(profile_dir(state.config_root, profile.name) / WORKFLOWS_DIR, wf, doc, path)
    errors = validate(wf, state.registry, None, known, doc=doc, calls=calls)
    return Checked(
        name, path, text, sha, wf, errors, infos, [] if for_start else missing, calls, pn
    )


def error_out(errors: list[ValidationError]) -> list[WorkflowError]:
    return [
        WorkflowError(path=e.path, message=e.message, line=e.line, column=e.column) for e in errors
    ]


@router.get("", response_model=list[WorkflowSummary], responses=ERROR_RESPONSES)
async def list_workflows(profile: Annotated[str, Query()], state: State) -> list[WorkflowSummary]:
    p = get_profile(state, profile)
    hidden = _env_backed(state, p)
    out: list[WorkflowSummary] = []
    for name, paths in workflow_files(state, profile).items():
        for path in paths:
            c = check(state, p, name, path, {}, hidden=hidden)
            out.append(
                WorkflowSummary(
                    name=name,
                    path=str(path),
                    sha256=c.sha256,
                    valid=not c.errors and len(paths) == 1,
                    trusted=c.trusted(state),
                    vars=c.vars,
                    missing_vars=c.missing_vars,
                    steps=steps_info(state, c),
                )
            )
    return out


@router.get("/{name}", response_model=WorkflowDetail, responses=ERROR_RESPONSES)
async def get_workflow(name: str, profile: Annotated[str, Query()], state: State) -> WorkflowDetail:
    p = get_profile(state, profile)
    c = check(state, p, name, find_workflow(state, profile, name), {})
    return WorkflowDetail(
        name=name,
        path=str(c.path),
        sha256=c.sha256,
        valid=not c.errors,
        trusted=c.trusted(state),
        yaml=c.text,
        errors=error_out(c.errors),
        vars=c.vars,
        missing_vars=c.missing_vars,
        called=c.called(state),
        steps=steps_info(state, c),
    )


def _select_query(step: StepSpec, step_type: object) -> str | None:
    if not getattr(step_type, "selects", False):
        return None
    query = step.with_.get("query", "")
    return query if isinstance(query, str) else None


def steps_info(state: ServerState, c: Checked) -> list[WorkflowStepInfo]:
    if c.workflow is None:
        return []
    wf = expand(c.workflow, c.calls) if c.calls is not None else c.workflow
    out: list[WorkflowStepInfo] = []
    for step in wf.steps:
        try:
            step_type = state.registry.step_type(step.uses)
        except KeyError:
            step_type = None
        out.append(
            WorkflowStepInfo(
                id=step.id,
                uses=step.uses,
                may_wait=may_wait(step, step_type) if step_type is not None else False,
                select_query=_select_query(step, step_type) if step_type is not None else None,
            )
        )
    return out


@router.post("/{name}/validate", response_model=ValidateResult, responses=ERROR_RESPONSES)
async def validate_workflow(
    name: str, profile: Annotated[str, Query()], state: State
) -> ValidateResult:
    """Validation errors plus the static safety report (API-4, SECURITY-11)."""
    p = get_profile(state, profile)
    return validate_result(state, p, check(state, p, name, find_workflow(state, profile, name), {}))


def validate_result(state: ServerState, p: Profile, c: Checked) -> ValidateResult:
    plugins = enabled_plugins(p.beets.beetsdir) if c.workflow is not None else []
    findings = (
        safety_report(c.workflow, c.calls, beets_plugins=plugins).findings
        if c.workflow is not None
        else []
    )
    return ValidateResult(
        valid=not c.errors,
        errors=error_out(c.errors),
        safety=[
            SafetyFinding(step_id=f.step_id, kind=f.kind, detail=f.detail, workflow=f.workflow)
            for f in findings
        ],
        sha256=c.sha256,
        trusted=c.trusted(state),
        called=c.called(state),
        missing_vars=c.missing_vars,
        warnings=workflow_warnings(c.workflow, c.calls, p),
    )


@router.post("/check", response_model=ValidateResult, responses=ERROR_RESPONSES)
async def check_workflow(
    body: WorkflowCheck, profile: Annotated[str, Query()], state: State
) -> ValidateResult:
    """Validate text that isn't saved (WORKFLOW-EDIT-8): nothing is written."""
    check_name(body.name)
    if len(body.yaml.encode("utf-8", errors="replace")) > MAX_WORKFLOW_BYTES:
        raise ApiError(413, "too_large", "a workflow file may be at most 1 MiB")
    p = get_profile(state, profile)
    path = _target(state, profile, body.name)
    c = check_text(state, p, body.name, path, body.yaml, workflow_hash(body.yaml), {})
    return validate_result(state, p, c)


def _target(state: ServerState, profile: str, name: str) -> Path:
    """The file ``name`` is in, or the one a save would create."""
    matches = workflow_files(state, profile).get(name, [])
    if len(matches) > 1:
        names = ", ".join(m.name for m in matches)
        raise ApiError(409, "ambiguous_workflow_name", f"'{name}' matches {names}")
    if matches:
        return matches[0]
    return profile_dir(state.config_root, profile) / WORKFLOWS_DIR / f"{name}.yaml"


@router.put("/{name}", response_model=ValidateResult, responses=ERROR_RESPONSES)
async def save_workflow(
    name: str, body: WorkflowSave, profile: Annotated[str, Query()], state: State
) -> ValidateResult:
    """Write the text as typed, only over the hash the editor loaded (WORKFLOW-EDIT-2, -3).
    Invalid text is saved too (-4). Saving never trusts (-6)."""
    check_name(name)
    p = get_profile(state, profile)
    try:
        data = body.yaml.encode("utf-8")
    except UnicodeEncodeError:
        raise ApiError(422, "validation_failed", "the text isn't valid UTF-8") from None
    if len(data) > MAX_WORKFLOW_BYTES:
        raise ApiError(413, "too_large", "a workflow file may be at most 1 MiB")
    path = _target(state, profile, name)
    if path.is_symlink():
        raise ApiError(400, "invalid_workflow_name", f"workflow '{name}' is a symbolic link")
    exists = path.is_file()
    if body.sha256 is None and exists:
        raise ApiError(409, "exists", f"workflow '{name}' already exists in profile '{profile}'")
    if body.sha256 is not None:
        if not exists:
            raise not_found(f"workflow '{name}' in profile '{profile}'")
        if workflow_hash(path.read_bytes()) != body.sha256:
            raise ApiError(
                409, "hash_mismatch", f"workflow '{name}' changed since it was loaded; reload it"
            )
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(path, data)
    sha = workflow_hash(data)
    publish_profile_event(
        state, profile, "workflow.saved", {"profile": profile, "name": name, "sha256": sha}
    )
    if state.triggers is not None:  # WORKFLOW-EDIT-7: disarm an untrusted change now
        await state.triggers.reconcile()
    return validate_result(state, p, check_text(state, p, name, path, body.yaml, sha, {}))


@router.post("/{name}/trust", response_model=TrustResult, responses=ERROR_RESPONSES)
async def trust_workflow(
    name: str,
    body: TrustRequest,
    profile: Annotated[str, Query()],
    state: State,
) -> TrustResult:
    """Trust exactly the content the user reviewed (API-14, SECURITY-12), with the
    called files it lists, each by its own hash (SUBWORKFLOW-13)."""
    p = get_profile(state, profile)
    path = find_workflow(state, profile, name)
    c = check(state, p, name, path, {})
    if not c.sha256 or c.errors:  # SEC-64: the same rule as `rifferr trust --profile`
        raise ApiError(422, "validation_failed", "; ".join(str(e) for e in c.errors))
    if c.sha256 != body.sha256:
        raise ApiError(
            409, "hash_mismatch", "the workflow changed since it was reviewed; review it again"
        )
    called = {f.path: f for f in called_trust(state.db, c.calls, profile)}
    for f in called.values():
        if not f.trusted and body.called.get(f.path) != f.sha256:
            raise ApiError(
                409,
                "hash_mismatch",
                f"called workflow '{f.path}' changed or wasn't reviewed; review it again",
            )
    for rel, sha in body.called.items():
        if rel not in called or called[rel].sha256 != sha:
            raise ApiError(
                409, "hash_mismatch", f"called workflow '{rel}' changed since it was reviewed"
            )
    workflows = profile_dir(state.config_root, profile) / WORKFLOWS_DIR
    # AI-SAFETY-REVIEW-13: note whether this content had an AI review; it covered the
    # called files too. A record only: it doesn't change what trust does.
    # Only a review that is still current counts (AI-SAFETY-REVIEW-14).
    review = AppWorkflowReviews(state.db).get(profile, c.sha256)
    at = None
    if review is not None and c.workflow is not None:
        folder = profile_dir(state.config_root, profile)
        key = review_inputs(folder, c.sha256, c.workflow, c.calls).key
        at = review.created_at if key == review.inputs_sha256 else None
    state.db.trust(c.sha256, str(path), "ui", profile, ai_review_at=at)  # SEC-63: this profile
    for rel, sha in body.called.items():
        state.db.trust(sha, str(workflows / rel), "ui", profile, ai_review_at=at)
    if state.triggers is not None:  # TRIGGERS-2: arm now, not at the next check
        await state.triggers.reconcile()
    return TrustResult(name=name, sha256=c.sha256, called=dict(body.called))
