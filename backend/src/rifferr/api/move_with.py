"""``ui.move_with``: the ``library.move`` step whose folder rules a bulk edit's move and
the "Out-of-place paths" card use (F-LIBRARY-HUB LIBRARY-HUB-17, -18, -21, -24).

The profile names the step as ``<workflow file>#<step id>``. Here the server reads that
workflow file, checks it, and copies the step's folder settings, so the app-built runs
lay albums out exactly as the named workflow does.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from pydantic import JsonValue

from rifferr.api.errors import ApiError
from rifferr.api.models import LibraryBulkEditBody
from rifferr.api.routes.workflows import check, workflow_source
from rifferr.api.state import ServerState
from rifferr.core.profile import Profile, merged_vars
from rifferr.core.workflow.interpolation import (
    InterpolationContext,
    InterpolationError,
    escape,
    interpolate,
)
from rifferr.profile_store import WORKFLOWS_DIR, profile_dir, workflow_paths

COPIED_KEYS = ("paths", "directory", "artifacts", "art_in_subfolders")
"""The only ``with:`` keys copied from the named step. Never ``stamp`` (it would reset
e.g. the date an album entered the library), ``show``, ``mode``, ``when`` or ``apply``."""


@dataclass(frozen=True)
class MoveWith:
    value: str
    file: str
    step: str
    problem: str | None = None
    settings: dict[str, JsonValue] = field(default_factory=dict[str, JsonValue])
    """The copied keys as the step writes them, ``directory`` left out."""
    directory: str | None = None
    """``directory`` with its ``{{ vars.* }}`` resolved; None: the backend's own."""

    @property
    def rules(self) -> str:
        """How the UI names the folder rules: ``final-move in main.yaml``."""
        return f"{self.step} in {self.file}"

    @property
    def notice(self) -> str:
        """What every tag card of a bulk edit with a move says (LIBRARY-HUB-21a)."""
        return (
            "Accepting also moves the album's folder to match the new tags "
            f"(folder rules: {self.rules})"
        )

    def step_with(self) -> dict[str, JsonValue]:
        """``with:`` for an app-built ``library.move`` step: the copied keys, ``directory``
        already resolved (escaped, so the engine reads it as literal text)."""
        params = dict(self.settings)
        if self.directory is not None:
            params["directory"] = escape(self.directory)
        params["in_library_only"] = True  # LIBRARY-HUB-22, -24
        return params


def resolve_move_with(state: ServerState, profile: Profile) -> MoveWith | None:
    """``ui.move_with`` checked now (LIBRARY-HUB-18); None when it is not set."""
    value = profile.ui.move_with
    if value is None:
        return None
    file, _, step_id = value.partition("#")
    bad = MoveWith(value, file, step_id)
    folder = profile_dir(state.config_root, profile.name) / WORKFLOWS_DIR
    path = folder / file
    if path not in workflow_paths(folder):
        return _problem(bad, f"{file} is not a workflow file in the profile's workflows folder")
    checked = check(state, profile, Path(file).stem, path, {})
    if checked.workflow is None or checked.errors:
        first = checked.errors[0].message if checked.errors else "it can't be read"
        return _problem(bad, f"{file} is not a valid workflow: {first}")
    step = next((s for s in checked.workflow.steps if s.id == step_id), None)
    if step is None:
        return _problem(bad, f"{file} has no step {step_id}")
    if step.uses != "library.move":
        return _problem(bad, f"step {step_id} in {file} is {step.uses}, not library.move")
    # Plain JSON: the loaded YAML may hold round-trip objects (anchors, comments).
    raw: dict[str, JsonValue] = json.loads(json.dumps(step.with_))
    settings = {k: raw[k] for k in COPIED_KEYS if k in raw and k != "directory"}
    directory = raw.get("directory")
    resolved: str | None = None
    if isinstance(directory, str):
        # As in a run of that workflow: profile vars, then its declared defaults (PROFILE-6).
        ctx = InterpolationContext(
            vars=merged_vars(profile.vars, checked.workflow.vars),
            profile={"name": profile.name},
        )
        try:
            resolved = interpolate(directory, ctx)
        except InterpolationError as exc:
            return _problem(bad, f"directory of step {step_id} in {file}: {exc}")
        if not Path(resolved).expanduser().is_absolute():
            return _problem(
                bad, f"directory of step {step_id} in {file} is not an absolute path: {resolved}"
            )
        resolved = str(Path(resolved).expanduser())
    return MoveWith(value, file, step_id, None, settings, resolved)


def _problem(bad: MoveWith, problem: str) -> MoveWith:
    return MoveWith(bad.value, bad.file, bad.step, problem)


def require_move_with(state: ServerState, profile: Profile) -> MoveWith:
    """The usable setting, or ``409 move_with_invalid`` (LIBRARY-HUB-21, -24)."""
    found = resolve_move_with(state, profile)
    if found is None:
        raise ApiError(409, "move_with_invalid", "ui.move_with is not set in profile.yaml")
    if found.problem is not None:
        raise ApiError(409, "move_with_invalid", found.problem)
    return found


def bulk_edit_source(
    body: LibraryBulkEditBody, move_with: MoveWith | None = None
) -> tuple[str, dict[str, str]]:
    """The run for a bulk Set/Delete field (LIBRARY-HUB-15): every match (or the given
    albums, LIBRARY-HUB-20), then one inline ``tags.script`` step, every change to review.
    Values travel as run-supplied vars, so the executor escapes them as literal text
    (SEC-22). With ``move_with``, a third step moves each accepted album's folder at once
    with that step's folder rules (LIBRARY-HUB-21)."""
    run_vars: dict[str, str] = {}
    actions: list[JsonValue] = []
    if body.set:
        values: dict[str, JsonValue] = {}
        for field, value in body.set.items():
            refs: list[str] = []
            for v in [value] if isinstance(value, str) else value:
                name = f"v{len(run_vars)}"
                run_vars[name] = v
                refs.append(f"{{{{ vars.{name} }}}}")
            values[field] = refs[0] if isinstance(value, str) else list(refs)
        actions.append({"name": "bulk-set", "set": values})
    if body.delete:
        actions.append({"name": "bulk-delete", "delete": list(body.delete)})
    select: dict[str, JsonValue] = {"query": body.query, "all": True}
    if body.album_ids is not None:
        select["album_ids"] = list(body.album_ids)
    params: dict[str, JsonValue] = {"actions": actions}
    edit: dict[str, JsonValue] = {
        "id": "edit",
        "uses": "tags.script",
        "apply": "review",
        "with": params,
    }
    if body.scope == "item":
        # Match once before either action can change a field used in the query.
        select["scope"] = params["scope"] = "item"
        if body.query.strip():
            edit["when"] = body.query
    steps: list[JsonValue] = [{"id": "select", "uses": "library.select", "with": select}, edit]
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
