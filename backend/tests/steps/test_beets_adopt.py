"""S-BEETS-ADOPT: the ``beets.adopt`` step against FakeBackend (BEETS-ADOPT-1, -2, -5, -6).
The beets side (grouping, plugins, files untouched, undo) is in
``tests/backends/beets/test_adopt.py``."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest

from rifferr.engine import RunState, StepTypeRegistry
from rifferr.steps.beets_adopt import BeetsAdoptParams, BeetsAdoptStep
from tests.steps.conftest import ShellHarness

FLOW = "name: t\nsteps:\n  - id: adopt\n    uses: beets.adopt\n"


class Harness(ShellHarness):
    def __init__(self, tmp_path: Path) -> None:
        environ = {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"}
        super().__init__(tmp_path, environ)
        self.engine.registry = StepTypeRegistry([BeetsAdoptStep(environ=environ)])
        self.music = tmp_path / "music"
        self.music.mkdir()
        self.backend.music_dirs = [self.music]

    def folder(self, name: str, *files: str) -> Path:
        path = self.music / name
        path.mkdir(parents=True)
        for f in files:
            (path / f).write_bytes(b"x")
        return path

    def batches(self, run: Any) -> list[list[str]]:
        """What the FakeBackend CLI printed for each batch: its arguments."""
        return [json.loads(line) for line in self.lines(run)]


@pytest.fixture
def h(tmp_path: Path) -> Harness:
    return Harness(tmp_path)


def flow(**with_: Any) -> str:
    return FLOW + (f"    with: {json.dumps(with_)}\n" if with_ else "")


def test_BEETS_ADOPT_1_parameters_and_defaults() -> None:
    p = BeetsAdoptParams.model_validate({})
    assert (p.path, p.timeout) == (None, "1h")


async def test_BEETS_ADOPT_1_defaults_to_the_library_folder(h: Harness) -> None:
    a = h.folder("A", "01.flac")
    run = await h.run(flow())
    assert run.state is RunState.succeeded, h.logs(run)
    ((cmd, run_id, sep, *folders),) = h.batches(run)
    assert (cmd, run_id, sep, folders) == ("adopt", run.id, "--", [str(a)])


async def test_BEETS_ADOPT_1_given_path(h: Harness, tmp_path: Path) -> None:
    other = tmp_path / "other" / "B"
    other.mkdir(parents=True)
    (other / "01.mp3").write_bytes(b"x")
    run = await h.run(flow(path=str(tmp_path / "other")))
    assert run.state is RunState.succeeded, h.logs(run)
    assert h.batches(run)[0][3:] == [str(other)]


@pytest.mark.parametrize("problem", ["missing", "file", "link", "no_library"])
async def test_BEETS_ADOPT_1_refuses_bad_folders(h: Harness, tmp_path: Path, problem: str) -> None:
    target = tmp_path / "target"
    if problem == "file":
        target.write_text("x")
    elif problem == "link":
        target.symlink_to(h.music)
    if problem == "no_library":
        h.backend.music_dirs = []
        src = flow()
    else:
        src = flow(path=str(target))
    run = await h.run(src)
    assert run.state is RunState.failed
    assert h.batches(run) == []


async def test_BEETS_ADOPT_2_leaves_out_albums_in_the_library_and_folders_without_music(
    h: Harness,
) -> None:
    h.folder("New", "01.flac", "cover.jpg")
    known = h.folder("Known", "01.flac")
    h.folder("Scans", "front.jpg")
    h.backend.add_album(
        {"album": "Known", "albumartist": "X", "items": [{"path": str(known / "01.flac")}]}
    )
    run = await h.run(flow())
    assert run.state is RunState.succeeded, h.logs(run)
    assert h.batches(run)[0][3:] == [str(h.music / "New")]
    info = [str(d["line"]) for d in h.logs(run, "info")]
    assert info[0] == f"looking for albums in {h.music}; on a large library this takes a while"
    assert info[1] == f"2 albums in {h.music}: 1 already in the library, 1 to add as they are"
    assert run.steps[0].outputs == {"found": 2, "in_library": 1, "adopted": 0}


async def test_BEETS_ADOPT_5_batches_of_100(h: Harness) -> None:
    for n in range(101):
        h.folder(f"{n:03}", "01.flac")
    run = await h.run(flow())
    assert run.state is RunState.succeeded, h.logs(run)
    assert [len(b) - 3 for b in h.batches(run)] == [100, 1]


async def test_BEETS_ADOPT_5_a_failed_batch_fails_the_step(h: Harness) -> None:
    h.folder("A", "01.flac")
    h.backend.cli = [sys.executable, "-c", "import sys; sys.exit(3)"]
    run = await h.run(flow())
    assert run.state is RunState.failed
    assert "adding batch 1" in str(run.steps[0].error)


async def test_BEETS_ADOPT_6_nothing_to_adopt(h: Harness) -> None:
    run = await h.run(flow())
    assert run.state is RunState.succeeded
    assert h.batches(run) == []
    assert run.steps[0].outputs == {"found": 0, "in_library": 0, "adopted": 0}
