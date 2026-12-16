"""Secrets out of event data: every string in nested JSON goes through the run's
redactor. Moved out of ``engine/executor.py``."""

from __future__ import annotations

from typing import Any, cast

from rifferr.core.profile import Redactor


def redact_data(value: Any, redactor: Redactor) -> Any:
    if isinstance(value, str):
        return redactor.redact(value)
    if isinstance(value, dict):
        items = cast(dict[str, Any], value).items()
        return {k: redact_data(v, redactor) for k, v in items}
    if isinstance(value, list):
        return [redact_data(v, redactor) for v in cast(list[Any], value)]
    return value
