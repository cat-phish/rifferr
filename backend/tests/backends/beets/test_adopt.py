"""S-BEETS-ADOPT against a real beets library in a temp profile (BEETS-ADOPT-2 .. -4, -7,
-8). The music folder is the temp profile's beets `directory`; no real music is touched.

Contract: ``beets.importer.tasks.albums_in_dir`` groups disc folders into one album, and
plugins register import hooks through ``import_stages`` / ``register_listener``."""

from __future__ import annotations

import hashlib
import shutil
import textwrap
from pathlib import Path

import mutagen

from rifferr.backends.beets import BeetsBackend, config
from rifferr.core.selection import Selection
from rifferr.core.workflow import load_workflow
from rifferr.engine import Engine, InMemoryEventSink, Run, RunState, StepTypeRegistry
from rifferr.steps.beets_adopt import BeetsAdoptStep
from rifferr.worker.import_undo import deletes_files, originals
from tests.backends.beets.conftest import FIXTURES, BeetsEnv

RUN = "01RUNBEETSADOPT00000000001"
RUN2 = "01RUNBEETSADOPT00000000002"
HOOK = """\
from beets.plugins import BeetsPlugin


class AdoptHook(BeetsPlugin):
    def __init__(self):
        super().__init__()
        self.import_stages = [self.stage]
        self.register_listener("import_task_start", self.started)

    def stage(self, session, task):
        for item in task.imported_items():
            item["hooked"] = "stage"
            item.store()

    def started(self, session, task):
        pass
"""
CONFIG = """
rifferr:
  file_tags:
    subgenres: { tag: SUBGENRE, multi: true }
"""


def copy(env: BeetsEnv, fixture: str, *parts: str) -> Path:
    dest = env.music.joinpath(*parts)
    shutil.copytree(FIXTURES / fixture, dest)
    return dest


def checksums(folder: Path) -> dict[str, str]:
    return {
        str(p.relative_to(folder)): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(folder.rglob("*"))
        if p.is_file()
    }


def backend_with_hook(env: BeetsEnv) -> BeetsBackend:
    plugdir = env.root / "plugins"
    plugdir.mkdir()
    (plugdir / "adopthook.py").write_text(HOOK)
    env.write_config(CONFIG)
    path = env.beetsdir / "config.yaml"
    path.write_text(
        path.read_text().replace("plugins: []", f"pluginpath: ['{plugdir}']\nplugins: [adopthook]")
    )
    config.load(env.beetsdir, lambda _sha: True)  # fixture plugins use pluginpath (SEC-62)
    return BeetsBackend(env.beetsdir.resolve())


async def adopt(backend: BeetsBackend, tmp_path: Path, run_id: str) -> tuple[Run, list[str]]:
    environ = {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path / "home"), "LANG": "C.UTF-8"}
    sink = InMemoryEventSink()
    engine = Engine(
        StepTypeRegistry([BeetsAdoptStep(environ=environ)]), sink, new_id=lambda: run_id
    )
    src = "name: adopt\nsteps:\n  - {id: adopt, uses: beets.adopt, with: {timeout: 2m}}\n"
    wf, doc = load_workflow(textwrap.dedent(src), "wf.yaml")
    run = engine.create_run(
        wf,
        src.encode(),
        profile_name="main",
        profile_vars={},
        backend=backend,
        doc=doc,
        trusted=True,
        work_dir=tmp_path,
    )
    await engine.execute(run)
    logs = [str(e.data["line"]) for e in sink.since(run_id, 0) if e.type == "run.step.log"]
    return run, logs


async def test_BEETS_ADOPT_3_adds_albums_as_they_are(beets_env: BeetsEnv, tmp_path: Path) -> None:
    backend = backend_with_hook(beets_env)
    one = copy(beets_env, "album-flac", "Artist", "One")
    two = copy(beets_env, "album-flac", "Artist", "One (other edition)")  # same tags
    discs = beets_env.music / "Artist" / "Two Discs"
    copy(beets_env, "single-mp3", "Artist", "Two Discs", "Disc 1")
    copy(beets_env, "single-m4a", "Artist", "Two Discs", "Disc 2")
    track = next(one.glob("*.flac"))
    tagged = mutagen.File(track)  # pyright: ignore[reportPrivateImportUsage]
    assert tagged is not None
    tagged["SUBGENRE"] = ["Post-Rock", "Math Rock"]
    tagged.save()
    before = checksums(beets_env.music)

    run, logs = await adopt(backend, tmp_path, RUN)

    assert run.state is RunState.succeeded, logs
    assert checksums(beets_env.music) == before  # BEETS-ADOPT-7: no file changed
    albums = backend.query(Selection(run_id=RUN))
    folders = sorted(str(Path(a.items[0].path).parent) for a in albums)
    # Same-named editions are both kept; the disc folders are one album.
    assert len(albums) == 3, logs
    assert str(one) in folders
    assert str(two) in folders
    assert sum(1 for f in folders if f.startswith(str(discs))) == 1
    assert run.steps[0].outputs == {"found": 3, "in_library": 0, "adopted": 3}
    items = {Path(i.path): i for a in albums for i in a.items}
    assert items[track].fields.get("subgenres") == ["Post-Rock", "Math Rock"]  # C-FILE-TAGS
    # BEETS-ADOPT-4: the plugin with import hooks didn't run, and the log names it.
    assert all("hooked" not in i.fields for i in items.values())
    assert "plugins not loaded for this import: adopthook" in logs


async def test_BEETS_ADOPT_8_a_second_run_adds_nothing(beets_env: BeetsEnv, tmp_path: Path) -> None:
    backend = backend_with_hook(beets_env)
    copy(beets_env, "album-flac", "Artist", "One")
    first, logs = await adopt(backend, tmp_path, RUN)
    assert first.state is RunState.succeeded, logs
    copy(beets_env, "single-mp3", "Artist", "New")

    second, logs = await adopt(backend, tmp_path, RUN2)

    assert second.state is RunState.succeeded, logs
    assert second.steps[0].outputs == {"found": 2, "in_library": 1, "adopted": 1}
    assert len(backend.query(Selection(run_id=RUN))) == 1  # the first run's album stays its


def test_BEETS_ADOPT_4_plugins_with_import_hooks_are_left_out(beets_env: BeetsEnv) -> None:
    backend_with_hook(beets_env)
    kept, left_out = config.adopt_plugins()
    assert left_out == ["adopthook"]
    assert "adopthook" not in kept


def test_BEETS_ADOPT_7_undo_never_deletes_adopted_files(beets_env: BeetsEnv) -> None:
    """DASHBOARD-18: the files are in the run's input folder, or there is no input."""
    album = copy(beets_env, "album-flac", "Artist", "One")
    files = [str(p) for p in album.iterdir()]
    dirs = [beets_env.music]
    assert not deletes_files(files, dirs, originals(None))
    from rifferr.triggers import fs

    print_ = fs.input_fingerprint(beets_env.music)
    assert print_ is not None
    found = originals((str(beets_env.music), print_))
    assert found.intact
    assert not deletes_files(files, dirs, found)


def test_FILES_CLEANUP_12_library_files_finds_files_inside_the_library_folder(
    beets_env: BeetsEnv,
) -> None:
    """beets 2.x stores paths inside `directory` relative to it (BEETS-ADOPT-2 relies on
    finding them)."""
    backend = beets_env.backend()
    backend.import_folder(beets_env.inbox_album(), "quiet", None, run_id=RUN)  # copies in
    (album,) = backend.query(Selection(run_id=RUN))
    paths = [Path(i.path) for i in album.items]
    assert all(p.is_relative_to(beets_env.music) for p in paths)
    assert backend.library_files(paths) == set(paths)
