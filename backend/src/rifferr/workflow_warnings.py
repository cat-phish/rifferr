"""Warnings about a valid workflow that likely doesn't do what its author means. Shown by
``rifferr validate`` and the web editor alike; they never block saving, trusting or running.
"""

from __future__ import annotations

import re
import shlex

from rifferr.core.profile import Profile
from rifferr.core.workflow import Workflow
from rifferr.core.workflow.calls import Calls

_SINGLE_COLON = re.compile(r"^[-^]?([A-Za-z_][A-Za-z0-9_]*):(?!:)(.+)$")


def query_lints(query: str) -> list[str]:
    """B-106: terms like ``genres:^$`` look like a regular expression but are a substring
    match for the text ``^$`` (one colon), so they match nothing."""
    try:
        terms = shlex.split(query)
    except ValueError:
        terms = query.split()
    out: list[str] = []
    for term in terms:
        m = _SINGLE_COLON.match(term)
        if m and (m[2].startswith("^") or (m[2].endswith("$") and not m[2].endswith("\\$"))):
            field = m[1]
            out.append(
                f"'{term}' matches the text {m[2]!r}, not a regular expression; write "
                f"'{field}::{m[2]}' for one (an empty field: '^{field}::.')"
            )
    return out


def workflow_warnings(
    workflow: Workflow | None, calls: Calls | None, profile: Profile | None
) -> list[str]:
    """Every warning for ``workflow`` and the files it calls; profile checks need ``profile``."""
    flows = [workflow, *(f.workflow for f in (calls.files.values() if calls else ()))]
    steps = [s for w in flows if w is not None for s in w.steps]
    out: list[str] = []
    for step in steps:
        query = step.with_.get("query")
        for text in (step.when, query if isinstance(query, str) else None):
            if text and "{{" not in text:
                out += [f"step '{step.id}': {lint}" for lint in query_lints(text)]
        options = step.with_.get("options") if step.uses == "beets.import" else None
        if isinstance(options, dict):
            for key in ("move", "copy"):  # B-113: beets takes only the music files
                if str(options.get(key)).lower() in ("true", "yes", "on", "1"):  # pyright: ignore[reportUnknownMemberType]
                    out.append(
                        f"step '{step.id}': with {key}: yes beets takes only the music files; "
                        "cue sheets, logs and images stay in the input folder. Import in place "
                        "and use library.move with artifacts to take them along"
                    )
    if profile is not None and not profile.notify.targets:  # B-114
        out += [
            f"step '{s.id}': profile '{profile.name}' has no notify.targets, so it sends nothing"
            for s in steps
            if s.uses == "notify"
        ]
    return out
