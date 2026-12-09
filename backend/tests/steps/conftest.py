from __future__ import annotations

import json
import os
import shutil
import sys
import textwrap
from pathlib import Path
from typing import Any

import pytest

from rifferr.backends.base import RUN_MARKER
from rifferr.backends.fake import FakeBackend
from rifferr.core.profile import ProfileFile, Redactor
from rifferr.core.workflow import load_workflow, validate
from rifferr.engine import Engine, InMemoryEventSink, Run, SecretAccess, StepTypeRegistry
from rifferr.steps import shell
from tests.backends.beets.conftest import beets_env  # noqa: F401  (shared fixture)
from tests.engine.conftest import FixedClock

#: PATH for shell-step tests: ``/usr/bin:/bin`` plus wherever this host keeps the tools the tests
#: run, since some systems (e.g. NixOS) have only ``env`` and ``sh`` there.
STEP_PATH = os.pathsep.join(
    dict.fromkeys(
        ["/usr/bin", "/bin"]
        + [
            os.path.dirname(w)
            for t in ("sh", "echo", "tr", "ls", "pwd", "true")
            if (w := shutil.which(t))
        ]
    )
)

RUN_ID = "01RUN000000000000000000001"


class ShellHarness:
    def __init__(self, tmp_path: Path, environ: dict[str, str]) -> None:
        self.tmp = tmp_path
        self.environ = environ
        self.sink = InMemoryEventSink()
        ids = iter(f"01RUN{n:021d}" for n in range(1, 1000))
        self.engine = Engine(
            StepTypeRegistry([shell.ShellStep(environ=environ)]),
            self.sink,
            clock=FixedClock(),
            new_id=lambda: next(ids),
            cancel_grace=0.5,
        )
        self.backend = FakeBackend(env={"BEETSDIR": "/beets"})
        self.work_dir = tmp_path / "profile"
        self.work_dir.mkdir()

    def album(self, name: str, items: list[dict[str, Any]] | None = None, **fields: Any) -> Path:
        path = self.tmp / "music" / name
        path.mkdir(parents=True)
        spec = {"album": name, "albumartist": "Artist", RUN_MARKER: RUN_ID, **fields}
        self.backend.add_album({**spec, "path": str(path), "items": items or []})
        return path

    def create(
        self,
        src: str,
        *,
        trusted: bool = True,
        vars: dict[str, str] | None = None,
        secrets: SecretAccess | None = None,
        redactor: Redactor | None = None,
        settings: ProfileFile | None = None,
    ) -> Run:
        text = textwrap.dedent(src)
        wf, doc = load_workflow(text, "wf.yaml")
        return self.engine.create_run(
            wf,
            text.encode(),
            profile_name="main",
            profile_vars=vars or {},
            backend=self.backend,
            doc=doc,
            trusted=trusted,
            work_dir=self.work_dir,
            secrets=secrets,
            redactor=redactor,
            profile_settings=settings,
        )

    async def run(self, src: str, **kwargs: Any) -> Run:
        run = self.create(src, **kwargs)
        await self.engine.execute(run)
        return run

    def logs(self, run: Run, stream: str | None = None) -> list[dict[str, Any]]:
        return [
            dict(e.data)
            for e in self.sink.since(run.id, 0)
            if e.type == "run.step.log" and (stream is None or e.data["stream"] == stream)
        ]

    def lines(self, run: Run, stream: str = "stdout") -> list[str]:
        return [str(d["line"]) for d in self.logs(run, stream)]


@pytest.fixture
def sh(tmp_path: Path) -> ShellHarness:
    return ShellHarness(tmp_path, {"PATH": STEP_PATH, "LANG": "C.UTF-8"})


PY = sys.executable
PRINT_ENV = "import json, os; print(json.dumps(dict(os.environ)))"


def step(with_: dict[str, Any], *, id: str = "s", extra: str = "") -> str:
    """A one-step workflow; ``with`` is written as JSON (valid YAML flow)."""
    return f"name: t\nsteps:\n  - id: {id}\n    uses: shell\n{extra}    with: {json.dumps(with_)}\n"


def errors(src: str) -> list[str]:
    wf, doc = load_workflow(textwrap.dedent(src), "wf.yaml")
    return [str(e) for e in validate(wf, StepTypeRegistry([shell.ShellStep()]), doc=doc)]
