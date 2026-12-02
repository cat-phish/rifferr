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
