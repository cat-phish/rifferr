"""The ``beets.adopt`` step (S-BEETS-ADOPT): add the music already in a folder (by default
the library folder) to the library as it is: no lookups, no tag writes, no file moves.

The backend plans the commands (album grouping, albums already in the library left out,
plugins with import hooks left out); the step runs them as subprocesses, batch by batch.
"""

from __future__ import annotations

import asyncio
import os
import tempfile
from collections.abc import Mapping
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from rifferr.backends.base import BackendCapabilities
from rifferr.core.duration import Duration, parse_duration
from rifferr.engine import StepContext, StepFailure, StepResult
from rifferr.steps.beets_import import _escaping_links  # pyright: ignore[reportPrivateUsage]
from rifferr.steps.process import run_process
from rifferr.steps.shell import inherited_env


class BeetsAdoptParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str | None = Field(
        default=None,
        description="Folder whose albums to add as they are; default the library folder "
        "(beets `directory`)",
    )
    timeout: Duration = Field(
        default="1h", description="Stop a batch of 100 albums after this long"
    )


class BeetsAdoptStep:
    name = "beets.adopt"
    run_level = True  # brings albums in, like beets.import (LANES-6)
    params_model = BeetsAdoptParams
    requires = BackendCapabilities(adopt=True, files=True, query=True)

    def __init__(self, environ: Mapping[str, str] | None = None) -> None:
        self._environ = environ

    async def run(self, ctx: StepContext) -> StepResult:
        params = ctx.params
        assert isinstance(params, BeetsAdoptParams)
        path = _folder(ctx, params.path)
        escaping = await asyncio.to_thread(_escaping_links, path)
        if escaping:
            raise StepFailure(f"folder {path} holds a symbolic link that leaves it: {escaping}")
        environ = os.environ if self._environ is None else self._environ
        env = {
            **inherited_env(ctx, environ),
            **(ctx.backend.command_env() if ctx.backend.capabilities.command_env else {}),
        }
        with tempfile.TemporaryDirectory(prefix="rifferr-adopt-") as scratch:
            ctx.log(f"looking for albums in {path}; on a large library this takes a while")
            # In a thread: the scan reads every folder, and the run's events must keep flowing.
            plan = await asyncio.to_thread(ctx.backend.adopt_plan, path, ctx.run_id, Path(scratch))
            todo = plan.found - plan.in_library
            ctx.log(
                f"{plan.found} albums in {path}: {plan.in_library} already in the library, "
                f"{todo} to add as they are"
            )
            if plan.left_out:
                ctx.log(f"plugins not loaded for this import: {', '.join(plan.left_out)}")
            for number, argv in enumerate(plan.commands, start=1):
                if ctx.cancelled:
                    break
                ctx.log(f"batch {number} of {len(plan.commands)}")
                problem = await run_process(
                    ctx,
                    argv,
                    cwd=None,
                    env=env,
                    timeout=parse_duration(params.timeout).total_seconds(),
                    timeout_text=params.timeout,
                )
                if problem is not None and not ctx.cancelled:
                    raise StepFailure(f"adding batch {number}: {problem}")
        adopted = len(ctx.albums())
        if not ctx.cancelled:
            ctx.log(f"added {adopted} albums")
        return StepResult(
            outputs={"found": plan.found, "in_library": plan.in_library, "adopted": adopted}
        )


def _folder(ctx: StepContext, given: str | None) -> Path:
    """BEETS-ADOPT-1: ``path``, else the backend's first library folder."""
    if given is None:
        dirs = ctx.backend.library_dirs()
        if not dirs:
            raise StepFailure("no path given and the library has no folder (beets `directory`)")
        path = dirs[0]
    else:
        path = Path(given)
    if path.is_symlink():
        raise StepFailure(f"folder {path} is a symbolic link; refusing to follow it")
    if not path.is_dir():
        raise StepFailure(f"folder {path} does not exist or is not a folder")
    return path
