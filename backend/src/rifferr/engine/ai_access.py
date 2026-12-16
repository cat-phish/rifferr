"""What steps see of AI tasks (C-AI-CORE): the answer type and the worker's side of
``ctx.ask_ai``. Moved out of ``engine/steps.py``, which re-exports them."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Protocol

from pydantic import BaseModel, JsonValue


class AIAnswer(BaseModel):
    """A validated AI task result as steps see it (C-AI-CORE AI-CORE-9)."""

    value: JsonValue
    rejected: list[dict[str, JsonValue]] = []
    usage: dict[str, JsonValue] = {}
    provider: str
    model: str
    prompt_version: int
    cached: bool = False


class AIUnavailableError(Exception):
    """An AI task gave no answer: not configured, a bad file, or attempts ran out."""


AIEmit = Callable[[str, dict[str, JsonValue]], None]


class AIAccess(Protocol):
    """The worker's side of ``ctx.ask_ai``: runs an installed AI task (C-AI-CORE).
    Steps never see providers, keys or hosts."""

    @property
    def configured(self) -> bool: ...

    async def run_task(
        self,
        task: str,
        input: Mapping[str, JsonValue],
        *,
        provider: str | None,
        target: str,
        emit: AIEmit,
        retries: int = 2,
        refresh: bool = False,
    ) -> AIAnswer: ...
