"""Cover art through ChangeSets in BeetsBackend (S-COVERS-SEARCH COVERS-SEARCH-16, -17, -22)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from rifferr.artstore import ArtStore
from rifferr.backends import localfs
from rifferr.backends.beets import BeetsBackend
from rifferr.core.changeset import FieldChange, FileEffect, JournalEntry, TargetRef
from rifferr.core.covers import ART_FIELD, sha256_hex
from rifferr.core.selection import Selection
from rifferr.core.snapshot import AlbumSnapshot
from rifferr.engine.recovery import recover_pending
from rifferr.engine.undo import undo_entry
from tests.backends.beets.conftest import BeetsEnv
from tests.backends.beets.test_apply import album_ref, changeset, imported
from tests.covers.images import jpeg, png
from tests.engine.test_undo import Lib


def setup(env: BeetsEnv) -> tuple[BeetsBackend, ArtStore, AlbumSnapshot]:
    backend = env.backend(art=True)
    assert backend.art is not None
    return backend, backend.art, imported(env, backend)


def art_of(backend: BeetsBackend) -> tuple[str | None, str | None]:
    (album,) = backend.query(Selection())
    sha = album.fields.get(ART_FIELD)
    path = album.fields.get("artpath")
    return (sha if isinstance(sha, str) else None, path if isinstance(path, str) else None)


def set_art(ref: TargetRef, old: str | None, new: str | None) -> FieldChange:
    if new is None:
        return FieldChange(field=ART_FIELD, op="delete", old=old)
    return FieldChange(field=ART_FIELD, old=old, new=new)


def test_COVERS_SEARCH_16_set_art_places_the_file_and_snapshots_show_it(
    beets_env: BeetsEnv,
) -> None:
    backend, store, album = setup(beets_env)
    assert backend.capabilities.art
    assert ART_FIELD not in album.fields
    sha, _ = store.put(jpeg(800, 800))
    result = backend.apply(changeset(album_ref(album), set_art(album_ref(album), None, sha)))
    assert result.applied
    assert [(e.field, e.before, e.after) for e in result.effects] == [(ART_FIELD, None, sha)]
    now, path = art_of(backend)
    assert now == sha
    assert path is not None
    assert Path(path).parent == Path(album.path or "")
    assert Path(path).name == "cover.jpg"  # beets' art_filename default + the extension


def test_COVERS_SEARCH_16_replacing_art_keeps_the_old_image_in_the_store(
    beets_env: BeetsEnv,
) -> None:
    backend, store, album = setup(beets_env)
    ref = album_ref(album)
    first, _ = store.put(jpeg(800, 800, b"one"))
    second, _ = store.put(jpeg(900, 900, b"two"))
    backend.apply(changeset(ref, set_art(ref, None, first)))
    _, path = art_of(backend)
    assert path is not None
    store_dir = store.find(first)
    assert store_dir is not None
    store_dir.unlink()  # only the album folder has it now
    backend.apply(changeset(ref, set_art(ref, first, second)))
    assert art_of(backend)[0] == second
    assert store.has(first)  # copied in before beets replaced it


def test_COVERS_SEARCH_16_a_changed_cover_is_a_conflict(beets_env: BeetsEnv) -> None:
    backend, store, album = setup(beets_env)
    ref = album_ref(album)
    sha, _ = store.put(png(600, 600))
    result = backend.apply(changeset(ref, set_art(ref, "0" * 64, sha)))
    assert not result.applied
    assert [c.field for c in result.conflicts] == [ART_FIELD]
    assert art_of(backend) == (None, None)


def test_COVERS_SEARCH_16_check_refuses_items_and_images_not_stored(beets_env: BeetsEnv) -> None:
    backend, _, album = setup(beets_env)
    item = TargetRef(scope="item", id=album.items[0].id)
    missing = sha256_hex(b"nothing")
    problems = backend.check(changeset(item, set_art(item, None, missing)))
    assert [p.message for p in problems] == ["cover art belongs to albums"]
    problems = backend.check(changeset(album_ref(album), set_art(album_ref(album), None, missing)))
    assert problems[0].message.endswith("isn't in the art store")
    plain = beets_env.backend()
    assert not plain.capabilities.art
    problems = plain.check(changeset(album_ref(album), set_art(album_ref(album), None, missing)))
    assert [p.message for p in problems] == ["this library can't set cover art"]


def test_COVERS_SEARCH_17_undo_restores_the_old_art_or_removes_it(beets_env: BeetsEnv) -> None:
    backend, store, album = setup(beets_env)
    ref = album_ref(album)
    first, _ = store.put(jpeg(800, 800, b"one"))
    second, _ = store.put(png(900, 900, b"two"))
    backend.apply(changeset(ref, set_art(ref, None, first)))
    backend.apply(changeset(ref, set_art(ref, first, second)))
    _, png_path = art_of(backend)
    assert png_path is not None
    assert png_path.endswith("cover.png")
    # Undo builds the inverse: after -> before.
    backend.apply(changeset(ref, set_art(ref, second, first)))
    sha, path = art_of(backend)
    assert sha == first
    assert path is not None
    assert path.endswith("cover.jpg")
    backend.apply(changeset(ref, set_art(ref, first, None)))
    assert art_of(backend) == (None, None)
    assert not Path(path).exists()
    assert store.has(first)  # removed from the folder, never lost


def test_COVERS_SEARCH_16_an_image_beets_would_overwrite_is_kept(beets_env: BeetsEnv) -> None:
    backend, store, album = setup(beets_env)
    ref = album_ref(album)
    stray = Path(album.path or "") / "cover.jpg"
    stray.write_bytes(jpeg(500, 500, b"user's own"))  # not known to beets
    sha, _ = store.put(jpeg(1000, 1000))
    backend.apply(changeset(ref, set_art(ref, None, sha)))
    assert store.has(sha256_hex(jpeg(500, 500, b"user's own")))
    assert art_of(backend)[0] == sha


def test_COVERS_SEARCH_16_the_albums_own_image_becomes_the_cover_without_a_copy(
    beets_env: BeetsEnv,
) -> None:
    backend, store, album = setup(beets_env)
    ref = album_ref(album)
    own = Path(album.path or "") / "folder.jpg"
    own.write_bytes(jpeg(500, 500, b"came with it"))
    sha, _ = store.put(own.read_bytes())
    backend.apply(changeset(ref, set_art(ref, None, sha)))
    cover = own.with_name("cover.jpg")  # renamed to beets' cover name, not copied
    assert art_of(backend) == (sha, str(cover))
    assert not own.exists()
    (snapshot,) = backend.query(Selection())
    assert "rifferr_art_adopted" not in snapshot.fields
    assert all("rifferr_art_adopted" not in i.fields for i in snapshot.items)


def test_COVERS_SEARCH_17_removing_the_albums_own_image_keeps_the_file(
    beets_env: BeetsEnv,
) -> None:
    backend, store, album = setup(beets_env)
    ref = album_ref(album)
    own = Path(album.path or "") / "folder.jpg"
    own.write_bytes(jpeg(500, 500, b"came with it"))
    sha, _ = store.put(own.read_bytes())
    backend.apply(changeset(ref, set_art(ref, None, sha)))
    backend.apply(changeset(ref, set_art(ref, sha, None)))  # undo
    assert art_of(backend) == (None, None)
    assert sha256_hex(own.read_bytes()) == sha  # back under the name it came with
    assert not own.with_name("cover.jpg").exists()
    # Replacing it with another cover keeps the file too.
    backend.apply(changeset(ref, set_art(ref, None, sha)))
    other, _ = store.put(jpeg(900, 900, b"downloaded"))
    backend.apply(changeset(ref, set_art(ref, sha, other)))
    now, path = art_of(backend)
    assert now == other
    assert path is not None
    assert path.endswith("cover.jpg")
    assert not own.exists()
    kept = own.with_name("cover-original.jpg")  # picked by hand: kept under this name
    assert sha256_hex(kept.read_bytes()) == sha
    # A downloaded cover is still removed from the folder.
    backend.apply(changeset(ref, set_art(ref, other, None)))
    assert not Path(path).exists()


def test_COVERS_SEARCH_16_an_own_cover_jpg_is_kept_as_cover_original(
    beets_env: BeetsEnv,
) -> None:
    backend, store, album = setup(beets_env)
    ref = album_ref(album)
    own = Path(album.path or "") / "cover.jpg"
    own.write_bytes(jpeg(500, 500, b"came with it"))
    sha, _ = store.put(own.read_bytes())
    backend.apply(changeset(ref, set_art(ref, None, sha)))
    other, _ = store.put(jpeg(900, 900, b"downloaded"))
    backend.apply(changeset(ref, set_art(ref, sha, other)))
    kept = own.with_name("cover-original.jpg")
    assert sha256_hex(kept.read_bytes()) == sha
    assert art_of(backend) == (other, str(own))
    # Undo: the album's own image is the cover again.
    backend.apply(changeset(ref, set_art(ref, other, sha)))
    assert art_of(backend) == (sha, str(own))
    assert sha256_hex(own.read_bytes()) == sha
    assert not kept.exists()


def journaled(backend: BeetsBackend) -> Lib:
    h = Lib()
    h.backend = backend  # type: ignore[assignment]
    return h


def test_COVER_ADOPT_5_COVER_ADOPT_6_collision_undo_and_redo(beets_env: BeetsEnv) -> None:

    backend = beets_env.backend("art_filename: Front\n", art=True)
    backend.extensions = {"Jpeg": "jpg", "png": "jpg"}
    assert backend.art
    album = imported(beets_env, backend)
    h = journaled(backend)
    ref = album_ref(album)
    folder = Path(album.path or "")
    src, dst = folder / "Folder.JPEG", folder / "Front.jpg"
    original = folder / "Front-original-2.jpg"
    old, new = jpeg(100, 100), jpeg(900, 900)
    dst.write_bytes(old)
    src.write_bytes(new)
    (folder / "A.jpg").write_bytes(new)
    (folder / "Front-original.jpg").write_bytes(b"busy")
    sha, _ = backend.art.put(new)
    entry = h.apply((ref, [FieldChange(field=ART_FIELD, new=sha, art_source=src.name)]))
    assert entry.state == "applied"
    assert art_of(backend) == (sha, str(dst))
    assert not src.exists()
    assert (folder / "A.jpg").read_bytes() == new
    assert original.read_bytes() == old
    assert dst.read_bytes() == new
    assert (folder / "Front-original.jpg").read_bytes() == b"busy"
    other, _ = backend.art.put(png(900, 900))
    replaced = h.apply((ref, [set_art(ref, sha, other)]))
    assert dst.read_bytes() == png(900, 900)
    assert (folder / "Front-original-3.jpg").read_bytes() == new
    assert undo_entry(replaced.id, h.ctx()).undone
    assert art_of(backend) == (sha, str(dst))
    for conflict in (src, original, dst):
        conflict.write_bytes(b"later")
        assert not undo_entry(entry.id, h.ctx()).undone
        assert conflict.read_bytes() == b"later"
        if conflict == src:
            src.unlink()
        else:
            conflict.write_bytes(old if conflict == original else new)
    outcome = undo_entry(entry.id, h.ctx())
    assert outcome.undone
    assert outcome.undo_entry_id
    assert art_of(backend) == (None, None)
    assert src.read_bytes() == new
    assert dst.read_bytes() == old
    assert not original.exists()
    assert undo_entry(outcome.undo_entry_id, h.ctx()).undone
    assert art_of(backend) == (sha, str(dst))
    assert original.read_bytes() == old


@pytest.mark.parametrize("stage", ["before", "displaced", "renamed", "stored"])
def test_COVER_ADOPT_6_JOURNAL_3_recovery(beets_env: BeetsEnv, stage: str) -> None:

    backend, store, album = setup(beets_env)
    h = journaled(backend)
    src = Path(album.path or "") / "folder.jpg"
    dst = src.with_name("cover.jpg")
    backup = src.with_name("cover-original.jpg")
    src.write_bytes(jpeg(900, 900))
    dst.write_bytes(jpeg(100, 100))
    sha, _ = store.put(src.read_bytes())
    ref = album_ref(album)
    cs = h.changeset((ref, [set_art(ref, None, sha)]))
    pending = JournalEntry(
        id="crash",
        changeset_id=cs.id,
        profile="main",
        intended=cs.targets,
        created_at=h.now(),
        art_plans=backend.plan_art(cs),
    )
    assert src.exists()
    assert dst.exists()
    assert not backup.exists()
    h.journal.begin(JournalEntry.model_validate_json(pending.model_dump_json()))
    if stage == "stored":
        assert backend.apply(cs, art_plans=pending.art_plans).applied
    elif stage != "before":
        dst.rename(backup)
        if stage == "renamed":
            src.rename(dst)
    [done] = recover_pending(
        "main",
        journal=h.journal,
        store=h.store,
        backend=backend,
        emitter_for=h.emitter_for,
        now=h.now,
    )
    assert done.state == ("failed" if stage == "before" else "applied")
    assert done.uncertain == (stage in ("displaced", "renamed"))
    assert (src if src.exists() else dst).read_bytes() == jpeg(900, 900)
    assert (backup if backup.exists() else dst).read_bytes() == jpeg(100, 100)


def test_COVER_ADOPT_6_same_bytes_different_source_and_stale_choice(beets_env: BeetsEnv) -> None:

    backend, store, album = setup(beets_env)
    h = journaled(backend)
    ref = album_ref(album)
    data = jpeg(900, 900)
    sha, _ = store.put(data)
    h.apply((ref, [set_art(ref, None, sha)]))
    src = Path(album.path or "") / "Folder.jpg"
    cover = src.with_name("cover.jpg")
    choice = FieldChange(field=ART_FIELD, old=sha, new=sha, art_source=src.name)
    src.write_bytes(b"changed")
    assert h.apply((ref, [choice])).state == "failed"
    assert cover.read_bytes() == data
    src.write_bytes(data)
    entry = h.apply((ref, [choice]))
    assert not src.exists()
    assert src.with_name("cover-original.jpg").read_bytes() == data
    assert undo_entry(entry.id, h.ctx()).undone
    assert src.read_bytes() == data
    assert cover.read_bytes() == data


def test_COVER_ADOPT_6_failed_second_move_needs_review(
    beets_env: BeetsEnv, monkeypatch: pytest.MonkeyPatch
) -> None:

    backend, store, album = setup(beets_env)
    h = journaled(backend)
    ref = album_ref(album)
    src = Path(album.path or "") / "folder.jpg"
    src.write_bytes(jpeg(900, 900))
    dst = src.with_name("cover.jpg")
    dst.write_bytes(jpeg(100, 100))
    sha, _ = store.put(src.read_bytes())
    copy = localfs.copy_file

    def interrupted(effect: FileEffect) -> FileEffect:
        [pending] = h.journal.pending("main")
        assert pending.art_plans[0].moves[0].src == str(dst)
        if effect.src == str(src):
            raise OSError("interrupted")
        return copy(effect)

    monkeypatch.setattr(localfs, "copy_file", interrupted)
    with pytest.raises(OSError, match="interrupted"):
        h.apply((ref, [set_art(ref, None, sha)]))
    assert src.read_bytes() == jpeg(900, 900)
    assert src.with_name("cover-original.jpg").read_bytes() == jpeg(100, 100)
    assert h.journal.uncertain("main")


def test_COVER_ADOPT_6_same_size_and_mtime_cannot_hide_replacement(beets_env: BeetsEnv) -> None:

    backend, store, album = setup(beets_env)
    ref = album_ref(album)
    first, _ = store.put(jpeg(800, 800, b"one"))
    second, _ = store.put(jpeg(800, 800, b"two"))
    assert backend.apply(changeset(ref, set_art(ref, None, first))).applied
    assert art_of(backend)[0] == first
    cover = Path(album.path or "") / "cover.jpg"
    stamp = cover.stat().st_mtime_ns
    cover.write_bytes(jpeg(800, 800, b"new"))
    os.utime(cover, ns=(stamp, stamp))
    result = backend.apply(changeset(ref, set_art(ref, first, second)))
    assert not result.applied
    assert cover.read_bytes() == jpeg(800, 800, b"new")


def test_COVER_ADOPT_6_legacy_undo_uses_adopted_name(beets_env: BeetsEnv) -> None:

    backend, store, album = setup(beets_env)
    h = journaled(backend)
    ref = album_ref(album)
    src = Path(album.path or "") / "Folder.JPEG"
    src.write_bytes(jpeg(700, 700))
    sha, _ = store.put(src.read_bytes())
    entry = h.apply((ref, [set_art(ref, None, sha)]))
    old_body = entry.model_dump_json(exclude={"art_plans"})
    h.journal.entries[entry.id] = JournalEntry.model_validate_json(old_body)
    assert not src.exists()
    assert undo_entry(entry.id, h.ctx()).undone
    assert src.read_bytes() == jpeg(700, 700)
    assert art_of(backend) == (None, None)
