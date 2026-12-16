"""Run data must not reach a step's code (SEC-21): which strings of a step's parameters
are code, and the check that refuses run input, run-supplied variables and step outputs
in them. Moved out of ``engine/executor.py``."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import PurePath
from typing import Any, cast

from pydantic import BaseModel

from rifferr.core.profile import env_var_name
from rifferr.core.workflow.interpolation import Expression, rewrite
from rifferr.engine.steps import StepFailure

_SHELL_INTERPRETERS = frozenset({"sh", "bash", "zsh", "dash", "ash", "ksh", "fish"})
_CODE_INTERPRETERS = _SHELL_INTERPRETERS | frozenset(
    {"python", "python3", "perl", "ruby", "node", "php", "awk", "gawk", "mawk", "sed"}
)


def _inline_code_args(words: list[str]) -> list[str]:
    """Arguments of an argv list that an interpreter executes as code (e.g. ``sh -c ...``,
    ``bash -ec ...``, ``env python3 -u -c ...``)."""
    i = 0
    while i < len(words):
        base = PurePath(words[i]).name
        if base == "env":
            i += 1
            while i < len(words) and (words[i].startswith("-") or "=" in words[i]):
                i += 1
            continue
        break
    if i >= len(words):
        return []
    prog = PurePath(words[i]).name
    if prog not in _CODE_INTERPRETERS:
        return []
    code_flags = {"-c"} if prog in _SHELL_INTERPRETERS else {"-c", "-e", "-E", "-r"}
    out: list[str] = []
    j = i + 1
    while j < len(words):
        tok = words[j]
        if tok == "--":
            break
        if tok in code_flags:
            if j + 1 < len(words):
                out.append(words[j + 1])
            j += 2
            continue
        if (
            prog in _SHELL_INTERPRETERS
            and tok.startswith("-")
            and not tok.startswith("--")
            and len(tok) > 2
            and "c" in tok[1:]
        ):
            if j + 1 < len(words):
                out.append(words[j + 1])
            j += 2
            continue
        if (
            prog in ("python", "python3", "perl", "ruby", "node", "php")
            and tok.startswith("-")
            and not tok.startswith("--")
            and len(tok) > 2
            and tok[:2] in code_flags
        ):
            out.append(tok[2:])
            j += 1
            continue
        if tok.startswith("-"):
            j += 1
            continue
        break
    return out


def refuse_run_data_in_code(
    model: type[BaseModel], with_: Mapping[str, Any], run_supplied: frozenset[str]
) -> None:
    """SEC-21: a string in a field marked ``code_text`` (a shell command), or inline code
    passed to an interpreter in list form (``["sh", "-c", "..."]``), is code, so it may
    not contain data that comes from outside the workflow: the run input, variables the
    run's caller set, or step outputs. Those reach the process through its environment
    (``RIFFERR_RUN_INPUT``, ``RIFFERR_VAR_<NAME>``)."""
    for name, field in model.model_fields.items():
        extra = cast(Any, field.json_schema_extra)
        value: Any = with_.get(name)
        if not isinstance(extra, dict) or not extra.get("code_text"):  # type: ignore[reportUnknownMemberType]
            continue
        if isinstance(value, str):
            code_strings = [value]
        elif isinstance(value, list):
            code_strings = _inline_code_args([str(w) for w in cast(list[Any], value)])
        else:
            continue

        def check(expr: Expression, field_name: str = name) -> str:
            root, *rest = expr.path
            if root == "run" and rest == ["input"]:
                raise StepFailure(
                    f"{expr.text} can't be written into '{field_name}': it would be run as code. "
                    "Use $RIFFERR_RUN_INPUT"
                )
            if root == "vars" and len(rest) == 1 and rest[0] in run_supplied:
                raise StepFailure(
                    f"{expr.text} was set for this run and can't be written into "
                    f"'{field_name}': it would be run as code. "
                    f"Use ${env_var_name(rest[0])}"
                )
            if root == "steps":
                raise StepFailure(
                    f"{expr.text} can't be written into '{field_name}': step outputs may hold "
                    "data from outside the workflow and would be run as code"
                )
            return expr.text

        for code_str in code_strings:
            rewrite(code_str, check)
