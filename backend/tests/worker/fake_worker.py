"""A worker process with FakeBackend and test steps, for supervisor tests.

Run as a script: ``python tests/worker/fake_worker.py --profile p --db path``.
``RIFFERR_TEST_HEARTBEAT`` sets the heartbeat interval in seconds.
"""

from __future__ import annotations

import asyncio
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from pydantic import BaseModel, ConfigDict

from rifferr.backends.base import BackendCapabilities
from rifferr.backends.fake import FakeBackend
from rifferr.engine import StepContext, StepResult, StepTypeRegistry
from rifferr.steps.library_move import LibraryMoveStep
from rifferr.steps.library_select import LibrarySelectStep
from rifferr.steps.shell import ShellStep
from rifferr.steps.tagscript import TagScriptStep
from rifferr.steps.workflow_call import WorkflowCallStep
from rifferr.worker.process import main
from tests.engine.steps import ALL


class BlockParams(BaseModel):
    model_config = ConfigDict(extra="forbid")
    seconds: float


class BlockStep:
    """Blocks the worker's event loop, like a long synchronous beets call."""

    name = "test.block"
    run_level = True  # LANES-6: runs without albums
    params_model = BlockParams
    requires = BackendCapabilities()

    async def run(self, ctx: StepContext) -> StepResult:
        params = ctx.params
        assert isinstance(params, BlockParams)
        ctx.log("blocking")
        await asyncio.sleep(0.05)  # let the log line go out first
        time.sleep(params.seconds)
        return StepResult()


class NoParams(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PrintStep:
    """Writes to stdout directly, as careless plugins do."""

    name = "test.print"
    run_level = True  # LANES-6: runs without albums
    params_model = NoParams
    requires = BackendCapabilities()

    async def run(self, ctx: StepContext) -> StepResult:
        print("stray output from a plugin", flush=True)
        os.write(1, b"raw write to fd 1\n")
        ctx.log("printed")
        return StepResult()


class PromptStep:
    """Asks on stdin, as a beets plugin with no token does (B-074)."""

    name = "test.prompt"
    run_level = True
    params_model = NoParams
    requires = BackendCapabilities()

    async def run(self, ctx: StepContext) -> StepResult:
        answer = input("token? ")
        ctx.log(f"read {answer!r}")
        return StepResult()


class PidStep:
    name = "test.pid"
    run_level = True  # LANES-6: runs without albums
    params_model = NoParams
    requires = BackendCapabilities()

    async def run(self, ctx: StepContext) -> StepResult:
        return StepResult(outputs={"pid": os.getpid()})


class SlowFake(FakeBackend):
    """Each template evaluation takes RIFFERR_TEST_EVAL_DELAY seconds."""

    def evaluate(self, template, target):  # type: ignore[no-untyped-def]
        time.sleep(float(os.environ.get("RIFFERR_TEST_EVAL_DELAY", "0")))
        return super().evaluate(template, target)


def preview_library() -> FakeBackend:
    """For --read-only: a few albums, opened read-only (WORKER-11)."""
    fb = SlowFake()
    for n in range(int(os.environ.get("RIFFERR_TEST_ALBUMS", "3"))):
        fb.add_album(
            {"album": f"Album {n}", "albumtype": "ep", "items": [{"title": "a/b", "track": 1}]}
        )
    return fb.read_only_view() if os.environ.get("RIFFERR_TEST_WRITABLE") != "1" else fb


def preview_library_writable() -> FakeBackend:
    os.environ["RIFFERR_TEST_WRITABLE"] = "1"
    return preview_library()


def registry() -> StepTypeRegistry:
    return StepTypeRegistry(
        [
            *ALL,
            BlockStep(),
            PrintStep(),
            PromptStep(),
            PidStep(),
            ShellStep(),
            WorkflowCallStep(),
            LibrarySelectStep(),
            LibraryMoveStep(),
            TagScriptStep(),
        ]
    )


if __name__ == "__main__":
    sys.exit(
        main(
            sys.argv[1:],
            backend_factory=(
                (lambda profile: preview_library())
                if "--read-only" in sys.argv
                # The same albums as the read-only library, writable (F-TAG-GRID tests).
                else (
                    (lambda profile: preview_library_writable())
                    if os.environ.get("RIFFERR_TEST_MAIN_LIBRARY") == "1"
                    else (lambda profile: FakeBackend())
                )
            ),
            registry=registry(),
            heartbeat_interval=float(os.environ.get("RIFFERR_TEST_HEARTBEAT", "5")),
        )
    )
