"""What workflow validation needs to know about step types.

C-RUN's step registry (entry points) provides this; tests and the schema
exporter use ``StaticStepRegistry``.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol

from pydantic import BaseModel

from rifferr.backends.base import BackendCapabilities


@dataclass(frozen=True)
class StepTypeInfo:
    name: str
    params_model: type[BaseModel]
    requires: BackendCapabilities
    force_review: bool = False
    """ChangeSets always wait for review; ``apply: auto`` is invalid (CHANGESET-6)."""
    accepts_when: bool = True
    """False: the step isn't about albums, and ``when:`` is invalid (FILES-CLEANUP-2)."""
    selects: Callable[[Mapping[str, Any]], bool] | None = None
    """Given the raw ``with:``, whether the step picks existing library albums as the
    run's lanes (F-IN-PLACE). None: never."""
    later_steps: Mapping[str, str] = field(default_factory=dict[str, str])
    """``with:`` key -> step type: the key names a later step of that type
    (EDITION-RENAMES-6)."""
    auto_problem: Callable[[Mapping[str, Any]], str | None] | None = None
    """Given the raw ``with:``, why ``apply: auto`` is invalid here, or None
    (S-LIBRARY-EDITIONS LIBRARY-EDITIONS-4: not with AI)."""
    batchable: Callable[[Mapping[str, Any]], bool] | None = None
    """Given the raw ``with:``, whether the step may set ``batch:`` (F-BATCH-STEPS
    BATCH-STEPS-2). None: never."""


class StepRegistry(Protocol):
    def get(self, name: str) -> StepTypeInfo | None: ...
    def names(self) -> list[str]: ...


class StaticStepRegistry:
    def __init__(self, types: Iterable[StepTypeInfo]) -> None:
        self._types = {t.name: t for t in types}

    def get(self, name: str) -> StepTypeInfo | None:
        return self._types.get(name)

    def names(self) -> list[str]:
        return sorted(self._types)
