"""C-FOLDER-FACTS on the local filesystem: depth, symlinks, audio left out, missing folders."""

from __future__ import annotations

import codecs
from pathlib import Path

from rifferr.backends import localfs
from rifferr.core.folder_facts import FolderFact

FACTS = {"vinyl": FolderFact(glob="*.txt", contains="(?i)cartridge"), "any": FolderFact(glob="*")}


def album(tmp_path: Path) -> tuple[Path, list[str]]:
    root = tmp_path / "Artist" / "(1994) Grace"
    (root / "Disc 1").mkdir(parents=True)
    (root / "Disc 2").mkdir()
    items = [root / "Disc 1" / "01.flac", root / "Disc 2" / "01.flac"]
    for item in items:
        item.write_bytes(b"fLaC")
    return root, [str(i) for i in items]


def test_FOLDER_FACTS_2_subfolders_two_levels_deep_audio_left_out(tmp_path: Path) -> None:
    root, items = album(tmp_path)
    (root / "Disc 1" / "lineage.txt").write_bytes(
        codecs.BOM_UTF16_LE + "Audio-Technica cartridge".encode("utf-16-le")
    )
    (root / "Disc 1" / "Scans" / "deep").mkdir(parents=True)
    (root / "Disc 1" / "Scans" / "rip.txt").write_text("cartridge")  # level 2: found
    (root / "Disc 1" / "Scans" / "deep" / "x.txt").write_text("cartridge")  # level 3: not
    assert localfs.folder_fact_counts(FACTS, items) == {"vinyl": 2, "any": 2}


def test_FOLDER_FACTS_3_symlinks_are_skipped(tmp_path: Path) -> None:
    root, items = album(tmp_path)
    secret = tmp_path / "secret.txt"
    secret.write_text("cartridge")
    (root / "notes.txt").symlink_to(secret)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "a.txt").write_text("cartridge")
    (root / "linked").symlink_to(outside)
    assert localfs.folder_fact_counts(FACTS, items) == {"vinyl": 0, "any": 0}


def test_FOLDER_FACTS_3_read_head_refuses_paths_outside(tmp_path: Path) -> None:
    root, _ = album(tmp_path)
    (tmp_path / "x.txt").write_text("x")
    try:
        localfs.read_head(str(root), "../../x.txt", 10)
    except OSError:
        pass
    else:
        raise AssertionError("read outside the album folder")


def test_FOLDER_FACTS_4_unchanged_folder_is_read_once(tmp_path: Path) -> None:
    root, items = album(tmp_path)
    notes = root / "rip.txt"
    notes.write_text("cartridge")
    reads: list[str] = []
    original = localfs.read_head

    def counting(folder: str, rel: str, limit: int) -> bytes:
        reads.append(rel)
        return original(folder, rel, limit)

    localfs.read_head = counting  # type: ignore[assignment]
    try:
        first = localfs.folder_fact_counts(FACTS, items)
        second = localfs.folder_fact_counts(FACTS, items)
        notes.write_text("no gear here")
        third = localfs.folder_fact_counts(FACTS, items)
    finally:
        localfs.read_head = original
    assert (first["vinyl"], second["vinyl"], third["vinyl"]) == (1, 1, 0)
    assert reads == ["rip.txt", "rip.txt"]


def test_FOLDER_FACTS_6_missing_folder_gives_zero(tmp_path: Path) -> None:
    items = [str(tmp_path / "gone" / "01.flac")]
    assert localfs.folder_fact_counts(FACTS, items) == {"vinyl": 0, "any": 0}
    assert localfs.folder_fact_counts(FACTS, []) == {"vinyl": 0, "any": 0}
