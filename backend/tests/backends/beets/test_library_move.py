"""S-LIBRARY-MOVE with beets: destinations from beets path formats (contract tests) and
journaled moves of real files."""

from __future__ import annotations

import os
from datetime import UTC, datetime
from itertools import count
from pathlib import Path
from typing import Any

import pytest

from rifferr.backends.beets import BeetsBackend
from rifferr.backends.localfs import TMP_SUFFIX, remove_emptied_folders
from rifferr.core.changeset import ChangeSet, ChangeSource, JournalEntry
from rifferr.core.moves import (
    ArtifactRule,
    MoveBlocker,
    MoveConflict,
    MovePlan,
    MoveRenameOffer,
    MoveSettings,
    PathFormat,
)
from rifferr.core.selection import Selection
from rifferr.core.workflow import load_workflow
from rifferr.engine import InMemoryJournal
from rifferr.engine.changesets import ApplyOutcome, InMemoryChangeSetStore, apply_changeset
from rifferr.engine.recovery import recover_pending
from rifferr.engine.undo import UndoContext, undo_entry
from rifferr.steps import move_renames
from tests.backends.beets.conftest import BeetsEnv

RUN = "01RUNLIBRARYMOVE000000001"
# beets adds what tells two same-named albums apart (main.yaml, a kept deluxe edition).
AUNIQUE = "%aunique{albumartist album,albumdisambig albumtype label catalognum year,()}"
REGULAR = (
    f"%the{{$albumartist}}/%if{{$original_year,($original_year) }}$album{AUNIQUE} "
    "[%if{%ifgreater{$bitdepth,16,1},24-bit }$format]/"
    "%ifgreater{$disctotal,1,Disc %unpad{$disc}/}$track. $title"
)
SPLIT = (
    f"%the{{$albumartist}}/$album{AUNIQUE}%if{{$original_year, ($original_year)}} "
    "[%if{%ifgreater{$bitdepth,16,1},24-bit }$format]/"
    "%ifgreater{$disctotal,1,Disc %unpad{$disc}/}$track. $title"
)
CONFIG = f"""\
plugins: [the]
the:
  a: no
  format: "{{0}}, {{1}}"
paths:
  "albumkind::^(split|compilation)$": "{SPLIT}"
  default: "{REGULAR}"
"""


class Env:
    def __init__(self, beets_env: BeetsEnv, **fields: Any) -> None:
        self.env = beets_env
        self.backend: BeetsBackend = beets_env.backend(CONFIG)
        self.folder = beets_env.inbox_album()
        self.backend.import_folder(
            self.folder, "quiet", run_id=RUN, options={"copy": False, "move": False}
        )
        self.library = beets_env.root / "library2"
        self.set(
            albumartist="The Beatles",
            album="Abbey Road",
            original_year=1969,
            **fields,
        )
        self.journal = InMemoryJournal()
        self.store = InMemoryChangeSetStore()
        self._ids = count(1)

    def set(self, **fields: Any) -> None:
        with self.backend.library() as lib:
            [album] = lib.albums()
            for key, value in fields.items():
                album[key] = value
            album.store()
            for n, item in enumerate(album.items(), start=1):
                item.title = ["Come Together", "Something"][n - 1]
                item.track = n
                item.store()

    def item(self, **fields: Any) -> None:
        with self.backend.library() as lib:
            for item in lib.items():
                for key, value in fields.items():
                    item[key] = value
                item.store()

    def plan(self, **kw: Any) -> MovePlan:
        kw.setdefault("mode", "move")
        kw.setdefault("formats", None)
        kw.setdefault("directory", self.library)
        kw.setdefault("artifacts", [ArtifactRule(match=["*"])])
        [plan] = self.backend.plan_moves(Selection(run_id=RUN), **kw)
        return plan

    def rel(self, plan: MovePlan) -> list[str]:
        root = os.path.realpath(self.library)
        return [os.path.relpath(f.dst, root) for f in plan.files]

    def new_id(self) -> str:
        return f"id-{next(self._ids):03d}"

    def now(self) -> datetime:
        return datetime.now(UTC)

    def emitter_for(self, run_id: str | None, step_id: str | None) -> Any:
        return lambda type, data: None

    def apply(self, plan: MovePlan) -> ApplyOutcome:
        assert not plan.conflicts, plan.conflicts
        cs = ChangeSet(
            id=self.new_id(),
            profile="test",
            run_id=RUN,
            source=ChangeSource(kind="step", name="library.move"),
            created_at=self.now(),
            targets=[],
            files=plan.files,
        )
        self.store.add(cs)
        return apply_changeset(
            cs,
            backend=self.backend,
            journal=self.journal,
            store=self.store,
            new_id=self.new_id,
            now=self.now,
            emit=lambda type, data: None,
        )

    def paths(self) -> list[str]:
        [album] = self.backend.query(Selection(run_id=RUN))
        return [i.path for i in album.items]


@pytest.fixture
def env(beets_env: BeetsEnv) -> Env:
    return Env(beets_env)


def test_LIBRARY_MOVE_3_beets_destination_from_reference_pattern(env: Env) -> None:
    assert env.rel(env.plan()) == [
        "Beatles, The/(1969) Abbey Road [FLAC]/01. Come Together.flac",
        "Beatles, The/(1969) Abbey Road [FLAC]/02. Something.flac",
    ]


def test_LIBRARY_MOVE_3_disc_folder_only_for_multi_disc(env: Env) -> None:
    env.set(disctotal=2)  # beets reads album-level fields from the album in path formats
    env.item(disctotal=2, disc=1)
    assert env.rel(env.plan())[0] == (
        # beets pads $disc in paths; %unpad matches foobar2000's %discnumber% (question 2)
        "Beatles, The/(1969) Abbey Road [FLAC]/Disc 1/01. Come Together.flac"
    )


def test_LIBRARY_MOVE_3_24_bit_marked_in_folder_name(env: Env) -> None:
    env.item(bitdepth=24)
    assert env.rel(env.plan())[0].startswith("Beatles, The/(1969) Abbey Road [24-bit FLAC]/")


def test_LIBRARY_MOVE_3_query_specific_format_for_splits(env: Env) -> None:
    env.set(albumkind="split")
    assert env.rel(env.plan())[0] == "Beatles, The/Abbey Road (1969) [FLAC]/01. Come Together.flac"


def test_LIBRARY_MOVE_2_step_paths_override_profile_paths(env: Env) -> None:
    plan = env.plan(formats=[PathFormat(query="default", format="$album/$title")])
    assert env.rel(plan)[0] == "Abbey Road/Come Together.flac"


EXAMPLE = Path(__file__).parents[4] / "examples" / "workflows" / "main.yaml"


def test_LIBRARY_MOVE_3_reference_workflow_paths_match_the_pattern(env: Env) -> None:
    workflow, _ = load_workflow(EXAMPLE.read_text(), str(EXAMPLE))
    moves = {s.id: s for s in workflow.steps if s.uses == "library.move"}
    assert set(moves) == {"to-staging", "final-move"}
    formats = [PathFormat.model_validate(p) for p in moves["final-move"].with_["paths"]]
    kind_tail = SPLIT.split("/", 1)[1]
    assert [(f.query, f.format) for f in formats] == [
        ("albumkind:collab", f"ᐧCollaborations/{kind_tail}"),
        ("albumkind:compilation", f"ᐧCompilations/{kind_tail}"),
        ("albumkind:split", f"ᐧSplits/{kind_tail}"),
        ("albumkind:soundtrack", SPLIT),
        ("default", REGULAR),
    ]
    assert moves["final-move"].with_.get("art_in_subfolders") is True
    # Staging uses the same names, so the final move only changes the root folder.
    assert moves["to-staging"].with_["paths"] == moves["final-move"].with_["paths"]
    env.set(disctotal=2)
    env.item(disctotal=2, disc=1)
    assert env.rel(env.plan(formats=formats))[0] == (
        "Beatles, The/(1969) Abbey Road [FLAC]/Disc 1/01. Come Together.flac"
    )
    for kind, folder in (
        ("collab", "ᐧCollaborations"),
        ("compilation", "ᐧCompilations"),
        ("split", "ᐧSplits"),
        ("soundtrack", "Soundtrack"),
    ):
        env.set(albumkind=kind, albumartist="Soundtrack" if kind == "soundtrack" else "The Beatles")
        assert env.rel(env.plan(formats=formats))[0] == (
            f"{folder}/Abbey Road (1969) [FLAC]/Disc 1/01. Come Together.flac"
        )


def test_LIBRARY_MOVE_3_beets_replace_rules_apply(env: Env) -> None:
    env.set(album="AC/DC Live")
    assert "AC_DC Live" in env.rel(env.plan())[0]


def test_LIBRARY_MOVE_5_symlinked_destination_out_of_directory_conflicts(env: Env) -> None:
    outside = env.env.root / "elsewhere"
    outside.mkdir()
    env.library.mkdir()
    (env.library / "Beatles, The").symlink_to(outside)
    assert any("outside" in c for c in env.plan().conflicts)


def test_LIBRARY_MOVE_8_moves_real_files_and_updates_beets(env: Env) -> None:
    (env.folder / "rip.log").write_text("log")
    outcome = env.apply(env.plan())
    assert outcome.state == "applied", outcome.error
    root = os.path.realpath(env.library)
    assert all(p.startswith(root) for p in env.paths())
    assert all(Path(p).is_file() for p in env.paths())
    assert (Path(root) / "Beatles, The/(1969) Abbey Road [FLAC]/rip.log").read_text() == "log"
    assert not list(env.folder.glob("*.flac"))
    assert not list(Path(root).rglob(f"*{TMP_SUFFIX}"))


def test_LIBRARY_MOVE_8_copy_leaves_originals(env: Env) -> None:
    outcome = env.apply(env.plan(mode="copy"))
    assert outcome.state == "applied"
    assert len(list(env.folder.glob("*.flac"))) == 2
    assert all(p.startswith(os.path.realpath(env.library)) for p in env.paths())


def test_LIBRARY_MOVE_11_emptied_album_folder_outside_the_library_is_removed(env: Env) -> None:
    inbox = env.folder.parent
    assert env.apply(env.plan()).state == "applied"
    assert not env.folder.exists()
    assert inbox.is_dir()  # outside the library: only the folder that held the files goes


def test_LIBRARY_MOVE_11_folder_with_files_left_stays(env: Env) -> None:
    (env.folder / "notes.txt").write_text("keep")
    assert env.apply(env.plan(artifacts=[])).state == "applied"
    assert (env.folder / "notes.txt").read_text() == "keep"


def test_LIBRARY_MOVE_11_copy_removes_nothing(env: Env) -> None:
    assert env.apply(env.plan(mode="copy")).state == "applied"
    assert len(list(env.folder.glob("*.flac"))) == 2


def test_LIBRARY_MOVE_11_rename_in_the_library_removes_emptied_parents_not_the_root(
    env: Env,
) -> None:
    music = env.env.music
    assert env.apply(env.plan(directory=music)).state == "applied"
    old_artist = Path(os.path.realpath(music)) / "Beatles, The"
    assert old_artist.is_dir()
    env.set(albumartist="Wings")
    assert env.apply(env.plan(directory=music)).state == "applied"
    assert not old_artist.exists()  # album folder and its now-empty artist folder
    assert all(Path(p).is_file() for p in env.paths())
    assert music.is_dir()


def test_LIBRARY_MOVE_11_never_removes_a_root(tmp_path: Path) -> None:
    root = tmp_path / "library"
    (root / "Artist").mkdir(parents=True)
    removed = remove_emptied_folders(
        [str(root / "loose.flac"), str(root / "Artist/a.flac")], [str(root)]
    )
    assert removed == [os.path.realpath(root / "Artist")]
    assert root.is_dir()


def test_LIBRARY_MOVE_12_recovery_removes_temporary_files(env: Env) -> None:
    plan = env.plan(mode="copy")
    cs = ChangeSet(
        id="cs-crash",
        profile="test",
        run_id=RUN,
        source=ChangeSource(kind="step", name="library.move"),
        created_at=env.now(),
        targets=[],
        files=plan.files,
    )
    env.store.add(cs)
    entry = JournalEntry(
        id="j-crash",
        profile="test",
        changeset_id=cs.id,
        run_id=RUN,
        intended=[],
        files=plan.files,
        created_at=env.now(),
    )
    env.journal.begin(entry)
    env.backend.copy_file(plan.files[0])
    first = Path(plan.files[1].dst)
    first.parent.mkdir(parents=True, exist_ok=True)
    tmp = first.parent / f".{first.name}{TMP_SUFFIX}"
    tmp.write_bytes(b"half")
    [done] = recover_pending(
        "test",
        journal=env.journal,
        backend=env.backend,
        store=env.store,
        emitter_for=env.emitter_for,
        now=env.now,
    )
    assert [f.state for f in done.files] == ["copied", "planned"]
    assert not tmp.exists()
    assert env.paths()[0] == plan.files[0].dst


def test_LIBRARY_MOVE_13_undo_puts_files_and_paths_back(env: Env) -> None:
    before = env.paths()
    outcome = env.apply(env.plan())
    assert outcome.entry is not None
    assert not env.folder.exists()  # removed once emptied (LIBRARY-MOVE-11); undo recreates it
    ctx = UndoContext(
        backend=env.backend,
        journal=env.journal,
        store=env.store,
        new_id=env.new_id,
        now=env.now,
        emitter_for=env.emitter_for,
    )
    assert undo_entry(outcome.entry.id, ctx).undone
    assert env.paths() == before
    assert all(Path(p).is_file() for p in before)


def test_LIBRARY_MOVE_6c_beets_multidisc_art_in_subfolders_and_colliding_art_undo(
    env: Env,
) -> None:
    env.set(disctotal=2)
    with env.backend.library() as lib:
        [album] = lib.albums()
        items = sorted(album.items(), key=lambda i: i.track)
        items[0].disctotal = 2
        items[0].disc = 1
        items[0].store()
        items[1].disctotal = 2
        items[1].disc = 2
        items[1].store()
        cover = env.folder / "cover.jpg"
        cover.write_bytes(b"\xff\xd8\xff\xe0main-cover")
        album.artpath = os.fsencode(str(cover))
        album.store()
    (env.folder / "CD1").mkdir()
    (env.folder / "CD2").mkdir()
    (env.folder / "CD1" / "scan.jpg").write_bytes(b"disc1-scan")
    (env.folder / "CD2" / "scan.jpg").write_bytes(b"disc2-scan")
    rules = [ArtifactRule(match=["*.jpg"], to="Art"), ArtifactRule(match=["*"])]
    before = env.paths()
    plan = env.plan(directory=None, artifacts=rules, art_in_subfolders=True)
    assert not plan.conflicts, plan.conflicts
    outcome = env.apply(plan)
    assert outcome.state == "applied", outcome
    assert outcome.entry is not None
    dst = env.env.music / "Beatles, The" / "(1969) Abbey Road [FLAC]"
    assert (dst / "cover.jpg").read_bytes() == b"\xff\xd8\xff\xe0main-cover"
    assert (dst / "Disc 1" / "cover.jpg").read_bytes() == b"\xff\xd8\xff\xe0main-cover"
    assert (dst / "Disc 2" / "cover.jpg").read_bytes() == b"\xff\xd8\xff\xe0main-cover"
    assert (dst / "Art" / "CD1" / "scan.jpg").read_bytes() == b"disc1-scan"
    assert (dst / "Art" / "CD2" / "scan.jpg").read_bytes() == b"disc2-scan"
    assert not env.folder.exists()

    ctx = UndoContext(
        backend=env.backend,
        journal=env.journal,
        store=env.store,
        new_id=env.new_id,
        now=env.now,
        emitter_for=env.emitter_for,
    )
    assert undo_entry(outcome.entry.id, ctx).undone
    assert env.paths() == before
    assert (env.folder / "cover.jpg").read_bytes() == b"\xff\xd8\xff\xe0main-cover"
    assert (env.folder / "CD1" / "scan.jpg").read_bytes() == b"disc1-scan"
    assert (env.folder / "CD2" / "scan.jpg").read_bytes() == b"disc2-scan"
    assert not (dst / "Disc 1" / "cover.jpg").exists()
    assert not (dst / "Disc 2" / "cover.jpg").exists()
    assert not dst.exists()


def test_EDITION_RENAMES_9_beets_albums_in_finds_stored_relative_and_absolute_paths(
    env: Env,
) -> None:
    [album] = env.backend.query(Selection(run_id=RUN))
    assert env.backend.albums_in(str(env.folder)) == [album.id]  # absolute, outside the library
    assert env.backend.albums_in(str(env.folder / "nothing")) == []
    outcome = env.apply(env.plan(directory=None))  # into beets' own directory: stored relative
    assert outcome.state == "applied", outcome.error
    folder = os.path.dirname(env.paths()[0])
    assert env.backend.albums_in(folder) == [album.id]
    assert env.backend.albums_in(os.path.dirname(folder)) == [album.id]
    assert env.backend.albums_in(folder + " (Deluxe)") == []  # a prefix of the name only


def test_EDITION_RENAMES_11_beets_title_and_folder_move_in_one_undoable_changeset(
    env: Env,
) -> None:
    assert env.apply(env.plan()).state == "applied"
    [album] = env.backend.query(Selection(run_id=RUN))
    before = env.paths()
    settings = MoveSettings(directory=str(env.library))
    conflict = MoveConflict(
        id="m1",
        profile="test",
        run_id=RUN,
        step_id="into",
        album_id="album-0",
        label="another Abbey Road",
        conflicts=[],
        dst_dir=os.path.dirname(before[0]),
        settings=settings,
        created_at=env.now(),
    )
    conflict = conflict.model_copy(
        update={"rename": MoveRenameOffer(album="", blocker=MoveBlocker(
            album_id=album.id, label="The Beatles - Abbey Road", album="Abbey Road"))}
    )  # fmt: skip
    entries: list[str] = []

    def apply(cs: ChangeSet) -> str | None:
        env.store.add(cs)
        outcome = apply_changeset(
            cs,
            backend=env.backend,
            journal=env.journal,
            store=env.store,
            new_id=env.new_id,
            now=env.now,
            emit=lambda type, data: None,
        )
        assert outcome.entry is not None
        entries.append(outcome.entry.id)
        return outcome.error or (None if outcome.state == "applied" else outcome.state)

    rename = {"album_id": album.id, "album": "Abbey Road (Remaster)"}
    with pytest.MonkeyPatch.context() as mp:  # the run album: elsewhere, not in the way
        mp.setattr(move_renames, "_recheck", lambda *a: (env.plan(), None))
        assert move_renames.rename_first(env.backend, conflict, rename, set(), apply) is None
    assert len(entries) == 2  # the title, then the folder move with the retagged files
    root = os.path.realpath(env.library)
    assert next(os.path.relpath(p, root) for p in env.paths()) == (
        "Beatles, The/(1969) Abbey Road (Remaster) [FLAC]/01. Come Together.flac"
    )
    [renamed] = env.backend.query(Selection(run_id=RUN))
    assert renamed.fields["album"] == "Abbey Road (Remaster)"
    ctx = UndoContext(
        backend=env.backend,
        journal=env.journal,
        store=env.store,
        new_id=env.new_id,
        now=env.now,
        emitter_for=env.emitter_for,
    )
    for entry_id in reversed(entries):  # as Undo this run does: newest first
        outcome = undo_entry(entry_id, ctx)
        assert outcome.undone, outcome
    assert env.paths() == before
    [restored] = env.backend.query(Selection(run_id=RUN))
    assert restored.fields["album"] == "Abbey Road"
