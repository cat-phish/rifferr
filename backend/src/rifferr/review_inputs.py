"""What a workflow's AI safety review is sent, besides the workflow file itself, and a
fingerprint of all of it (F-AI-SAFETY-REVIEW AI-SAFETY-REVIEW-1, -14).

The fingerprint covers the workflow, the files it calls and the tag-script files its
``tags.script`` steps name. Editing any of them makes a stored review out of date.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from rifferr.core.workflow import Calls, StepSpec, Workflow, expand
from rifferr.script_store import ScriptPathError, resolve_script
from rifferr.steps.tagscript import TagScriptStep


@dataclass(frozen=True)
class ReviewInputs:
    called: dict[str, str]  # relative path -> text
    scripts: dict[str, str]  # scripts/<path> -> text
    unsent_scripts: list[str]
    key: str
    """SHA-256 of the workflow hash and every text above (AI-SAFETY-REVIEW-14)."""


def script_files(folder: Path, steps: Sequence[StepSpec]) -> tuple[dict[str, str], list[str]]:
    """The tag-script files ``tags.script`` steps name (``with.script``), read from the
    profile's ``scripts/`` folder, and the names that couldn't be read (a template in the
    name, a path outside the folder, a missing or non-UTF-8 file)."""
    sent: dict[str, str] = {}
    unsent: list[str] = []
    for step in steps:
        name = step.with_.get("script") if step.uses == TagScriptStep.name else None
        if not isinstance(name, str):
            continue
        key = f"scripts/{name}"
        if key in sent or key in unsent:
            continue
        try:
            sent[key] = resolve_script(folder, name).read_text(encoding="utf-8")
        except (ScriptPathError, OSError, UnicodeDecodeError):
            unsent.append(key)
    return sent, unsent


def review_inputs(
    profile_folder: Path, sha256: str, workflow: Workflow, calls: Calls | None
) -> ReviewInputs:
    called = {p: f.text for p, f in sorted((calls.files if calls else {}).items())}
    steps = expand(workflow, calls).steps if calls is not None else workflow.steps
    scripts, unsent = script_files(profile_folder, steps)
    blob = json.dumps(
        {"workflow": sha256, "called": called, "scripts": scripts, "unsent": unsent},
        sort_keys=True,
        ensure_ascii=False,
    )
    return ReviewInputs(called, scripts, unsent, hashlib.sha256(blob.encode()).hexdigest())
