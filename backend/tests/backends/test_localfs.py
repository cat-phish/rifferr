from __future__ import annotations

import hashlib
import os
from pathlib import Path

import pytest

from rifferr.backends import localfs
from rifferr.backends.base import FileMoveError
from rifferr.core.changeset import FileEffect, TargetRef


def test_copy_file_names_the_folder_that_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    src = tmp_path / "a.flac"
    src.write_bytes(b"x")
    dst = tmp_path / "lib" / "Artist" / "Album" / "a.flac"
    effect = FileEffect(
        target=TargetRef(scope="item", id="i1"),
        kind="item",
        src=str(src),
        dst=str(dst),
        mode="copy",
        size=1,
        sha256=hashlib.sha256(b"x").hexdigest(),
    )
    refused = str(tmp_path / "lib" / "Artist")

    def deny(path: str, exist_ok: bool = False) -> None:
        raise PermissionError(13, os.strerror(13), refused)

    monkeypatch.setattr(localfs.os, "makedirs", deny)
    with pytest.raises(FileMoveError, match=r"\(refused at .*/lib/Artist\): Permission denied"):
        localfs.copy_file(effect)


def _effect(src: Path, dst: Path, data: bytes) -> FileEffect:
    return FileEffect(
        target=TargetRef(scope="item", id="i1"),
        kind="item",
        src=str(src),
        dst=str(dst),
        mode="move",
        size=len(data),
        sha256=hashlib.sha256(data).hexdigest(),
    )


def test_LIBRARY_MOVE_8_an_unchanged_source_is_read_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    src = tmp_path / "a.flac"
    src.write_bytes(b"audio")
    planned = localfs.stat_hash(str(src))  # planning hashes it
    assert planned is not None
    reads: list[str] = []
    real = localfs._read_hash  # pyright: ignore[reportPrivateUsage]
    monkeypatch.setattr(localfs, "_read_hash", lambda p: reads.append(p) or real(p))
    done = localfs.copy_file(_effect(src, tmp_path / "lib" / "a.flac", b"audio"))
    assert done.state == "done"
    assert reads == []  # same inode, size, mtime and ctime: the planned digest stands


def test_LIBRARY_MOVE_8_a_same_size_rewrite_with_its_old_mtime_is_still_refused(
    tmp_path: Path,
) -> None:
    src = tmp_path / "a.flac"
    src.write_bytes(b"audio")
    assert localfs.stat_hash(str(src)) is not None
    before = src.stat()
    src.write_bytes(b"AUDIO")  # a tagger that keeps the size and restores the mtime
    os.utime(src, ns=(before.st_atime_ns, before.st_mtime_ns))
    with pytest.raises(FileMoveError, match="changed since it was planned"):
        localfs.copy_file(_effect(src, tmp_path / "lib" / "a.flac", b"audio"))


def test_LIBRARY_MOVE_8_size_stat_reads_no_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    src = tmp_path / "a.flac"
    src.write_bytes(b"audio")
    monkeypatch.setattr(localfs, "_read_hash", lambda p: pytest.fail("read " + p))
    assert localfs.stat_size(str(src)) == (5, "0" * 64)
    assert localfs.stat_size(str(tmp_path / "missing.flac")) is None
