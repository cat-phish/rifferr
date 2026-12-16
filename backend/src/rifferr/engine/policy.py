"""How a step's ChangeSets are applied and whether it can wait for review: the step's
settings and its type's attributes. Moved out of ``engine/executor.py``."""

from __future__ import annotations

from typing import Literal

from rifferr.core.workflow import StepSpec


def may_wait(spec: StepSpec, step_type: object) -> bool:
    """Whether the step can put something in the review queue (the step type's
    ``waits``; UI-REFRESH-13). A type without ``waits`` never does."""
    waits = getattr(step_type, "waits", None)
    if waits == "always":
        return True
    if waits != "apply":
        return False
    return bool(getattr(step_type, "force_review", False)) or (
        apply_policy(spec, step_type) == "review"
    )


def apply_policy(spec: StepSpec, step_type: object) -> str:
    """The step's ``apply``, or its type's ``default_apply`` when the workflow doesn't
    say (CHANGESET-6; ``covers.search`` defaults to ``auto``, COVERS-SEARCH-15)."""
    if "apply" in spec.model_fields_set:
        return spec.apply
    return str(getattr(step_type, "default_apply", spec.apply))


def source_kind(step_type: object) -> Literal["step", "ai"]:
    """``ai`` for a step type that declares ``source_kind = "ai"`` (CHANGESET-1)."""
    return "ai" if getattr(step_type, "source_kind", "step") == "ai" else "step"
