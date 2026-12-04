"""The ``beets.import`` step (S-BEETS-IMPORT; modes ``auto``/``interactive``: F-IMPORT-UI).

Uses only the LibraryBackend protocol: whatever library the profile's backend is.
"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from rifferr.backends.base import BackendCapabilities, ImportOutcome
from rifferr.core.changeset import ChangeSetProposal
from rifferr.core.duration import Duration, parse_duration
from rifferr.core.imports import extras_numbering, extras_rationale
from rifferr.core.workflow.safety import DESTRUCTIVE_DUPLICATE_ACTIONS
from rifferr.engine import StepContext, StepFailure, StepRefused, StepResult
from rifferr.engine.steps import ImportOptions


class ImporterOptions(BaseModel):
    """beets importer options a step may override for its own import (BEETS-IMPORT-4).
    Unset options come from the user's beets config. See
    https://beets.readthedocs.io/en/stable/reference/config.html#importer-options"""

    model_config = ConfigDict(extra="forbid", validate_by_name=True, validate_by_alias=True)

    copy_: bool | None = Field(default=None, alias="copy")  # "copy" would shadow BaseModel.copy
    move: bool | None = None
    link: bool | None = None
    hardlink: bool | None = None
    reflink: bool | Literal["auto"] | None = None
    write: bool | None = None
    autotag: bool | None = None
    quiet_fallback: Literal["skip", "asis"] | None = None
    duplicate_action: Literal["skip", "keep", "remove", "merge", "upgrade", "ask"] | None = Field(
        default=None,
        description="'ask' makes a duplicate an import decision in modes auto/interactive "
        "(IMPORT-UI-3); quiet mode skips it",
    )
    incremental: bool | None = None

    def overrides(self) -> dict[str, str | bool]:
        return {k: v for k, v in self.model_dump(by_alias=True).items() if v is not None}


class BeetsImportParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str = Field(description="Folder to import")
    mode: Literal["quiet", "auto", "interactive"] = Field(
        default="auto",
        description="quiet: strong matches or quiet_fallback; auto: strong matches, the rest "
        "wait as import decisions; interactive: every album waits (F-IMPORT-UI)",
    )
    set: dict[str, str] = Field(
        default_factory=dict[str, str],
        description="Fields stored on every imported album and its items (beets set_fields)",
    )
    options: ImporterOptions = Field(default_factory=ImporterOptions)
    source_field: str | None = Field(
        default=None,
        pattern=r"^[a-z][a-z0-9_]*$",
        description="Flexible attribute that stores each imported album's original folder "
        "name, e.g. source_folder (BEETS-IMPORT-21); never written to the files",
    )

    @field_validator("source_field")
    @classmethod
    def _not_a_fact(cls, value: str | None) -> str | None:
        if value is not None and value.startswith("rf_"):
            raise ValueError("source_field can't start with rf_ (album facts, C-ALBUM-FACTS)")
        return value

    decision_timeout: Duration | None = Field(
        default=None,
        description="Decide an unanswered import decision with on_timeout after this long "
        "(IMPORT-UI-10); default: wait indefinitely",
    )
    on_timeout: Literal["skip", "asis"] = "skip"

    @model_validator(mode="after")
    def _timeout_pair(self) -> Self:
        if "on_timeout" in self.model_fields_set and self.decision_timeout is None:
            raise ValueError("on_timeout needs a decision_timeout")
        if self.mode == "quiet" and self.decision_timeout is not None:
            raise ValueError("decision_timeout needs mode auto or interactive")
        return self


class BeetsImportStep:
    name = "beets.import"
    waits = "always"  # may put items in the review queue (UI-REFRESH-13)
    run_level = True  # LANES-6: brings the albums in, so runs before any lane exists
    params_model = BeetsImportParams
    requires = BackendCapabilities(import_=True)

    async def run(self, ctx: StepContext) -> StepResult:
        params = ctx.params
        assert isinstance(params, BeetsImportParams)
        action = params.options.duplicate_action
        if action in DESTRUCTIVE_DUPLICATE_ACTIONS and not ctx.trusted:  # SEC-08
            raise StepRefused(
                f"beets.import with duplicate_action: {action} can remove an album already "
                "in the library; it runs only in trusted workflows"
            )
        path = Path(params.path)
        if path.is_symlink():  # SEC-81: a checked input folder swapped for a link
            raise StepFailure(f"import folder {path} is a symbolic link; refusing to follow it")
        if not path.exists():
            raise StepFailure(f"import folder {path} does not exist")
        if not path.is_dir():
            raise StepFailure(f"import path {path} is not a folder")
        escaping = await asyncio.to_thread(_escaping_links, path)
        if escaping:
            raise StepFailure(
                f"import folder {path} holds a symbolic link that leaves it: {escaping}"
            )
        if params.mode != "quiet" and not ctx.backend.capabilities.import_decisions:
            raise StepFailure(
                f"this profile's backend can't ask about imports; mode '{params.mode}' "
                "needs import decisions (use mode: quiet)"
            )
        problems = [*ctx.backend.plugin_problems(), ctx.backend.lookup_problem()]
        for problem in problems:  # BEETS-IMPORT-19, -20
            if problem is not None:
                ctx.log(f"warning: {problem}")
        loop = asyncio.get_running_loop()

        def report(decision: ImportOutcome) -> None:
            loop.call_soon_threadsafe(_log_decision, ctx, decision)

        result = await asyncio.to_thread(
            ctx.backend.import_folder,
            path,
            params.mode,
            None,
            run_id=ctx.run_id,
            options=params.options.overrides(),
            set_fields=params.set,
            source_field=params.source_field,
            should_stop=lambda: ctx.cancelled,
            on_decision=report,
        )
        how = ImportOptions(
            options=params.options.overrides(),
            set_fields=dict(params.set),
            source_field=params.source_field,
            timeout=parse_duration(params.decision_timeout) if params.decision_timeout else None,
            on_timeout=params.on_timeout,
        )
        for album_id, extra_ids in result.extras.items():  # IMPORT-EXTRAS-2 .. -4
            for album in ctx.library_albums([album_id]):
                targets = extras_numbering(album, extra_ids)
                if targets:
                    ctx.propose(
                        ChangeSetProposal(
                            rationale=extras_rationale(len(extra_ids)), targets=targets
                        ),
                        apply_now=True,
                    )
        for question in result.questions:  # IMPORT-UI-4 .. -6
            ctx.request_import(question, how)
            ctx.log(f"waiting for an import decision: {question.path}")
        return StepResult(
            outputs={
                "imported": len(result.imported),
                "skipped": len(result.skipped),
                "duplicates": len(result.duplicates),
                "decisions": len(result.questions),
            }
        )


def _escaping_links(folder: Path) -> str | None:
    """SEC-02: the first symbolic link under ``folder`` (links are not followed while
    looking) whose target is not inside the real folder, or ``None``."""
    real = folder.resolve()
    for root, dirs, names in os.walk(folder, followlinks=False):
        dirs.sort()
        for name in sorted(dirs + names):
            link = Path(root, name)
            if link.is_symlink():
                try:
                    inside = link.resolve().is_relative_to(real)
                except (OSError, RuntimeError):
                    inside = False
                if not inside:
                    return str(link.relative_to(folder))
    return None


def _log_decision(ctx: StepContext, decision: ImportOutcome) -> None:
    reason = f": {decision.reason}" if decision.reason else ""
    ctx.log(f"{decision.outcome} {decision.path}{reason}")
    if decision.outcome == "imported":
        ctx.imported_folder(decision.path)  # IMPORT-UI-19
    if decision.outcome == "skipped":
        ctx.emit("run.step.import.skipped", path=decision.path, reason=decision.reason or "")
