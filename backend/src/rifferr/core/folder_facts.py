"""Folder facts (C-FOLDER-FACTS): counts of the files beside an album's audio.

Pure: the backend lists the album folder and reads files through the callables it passes
in. Nothing about vinyl or rip logs is built in; the profile names every fact.
"""

from __future__ import annotations

import codecs
import fnmatch
import posixpath
import re
from collections.abc import Callable, Iterable, Mapping, Sequence

from pydantic import BaseModel, ConfigDict, Field, field_validator

#: At most this many bytes of a file are matched against ``contains`` (FOLDER-FACTS-3).
MAX_BYTES = 256 * 1024
#: Subfolders below the album folder that are searched (FOLDER-FACTS-2).
MAX_DEPTH = 2


class FolderFact(BaseModel):
    """``rifferr.folder_facts.<name>``: files whose name matches ``glob`` and, when given,
    whose text matches ``contains`` (FOLDER-FACTS-1)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    glob: str = Field(min_length=1)
    contains: str | None = None

    @field_validator("contains")
    @classmethod
    def _regex(cls, value: str | None) -> str | None:
        if value is not None:
            try:
                re.compile(value)
            except re.error as exc:
                raise ValueError(f"contains is not a valid regex: {exc}") from None
        return value


def album_folder(item_paths: Iterable[str]) -> str | None:
    """The deepest folder holding every item (FOLDER-FACTS-2); None without paths."""
    dirs = [posixpath.dirname(p) for p in item_paths if p]
    if not dirs:
        return None
    try:
        return posixpath.commonpath(dirs)
    except ValueError:  # absolute and relative mixed
        return None


def decode(raw: bytes) -> str:
    """UTF-8, then UTF-16 when it starts with a BOM, then Latin-1 (FOLDER-FACTS-3)."""
    if raw.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return raw.decode("utf-16", errors="replace")
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("latin-1")


def count(
    facts: Mapping[str, FolderFact],
    files: Sequence[str],
    read: Callable[[str], bytes],
    note: Callable[[str], None] = lambda _: None,
) -> dict[str, int]:
    """Each fact's count over ``files`` (paths relative to the album folder, audio left
    out). ``read`` returns at most MAX_BYTES of a file or raises OSError; a file that
    can't be read counts as not matching and is passed to ``note`` by name."""
    texts: dict[str, str | None] = {}

    def text(path: str) -> str | None:
        if path not in texts:
            try:
                texts[path] = decode(read(path)[:MAX_BYTES])
            except OSError as exc:
                texts[path] = None
                note(f"folder facts: can't read {path}: {exc.strerror or type(exc).__name__}")
        return texts[path]

    out: dict[str, int] = {}
    for name, fact in facts.items():
        pattern = re.compile(fact.contains, re.IGNORECASE) if fact.contains else None
        n = 0
        for path in files:
            if not fnmatch.fnmatch(posixpath.basename(path).lower(), fact.glob.lower()):
                continue
            if pattern is not None:
                body = text(path)
                if body is None or not pattern.search(body):
                    continue
            n += 1
        out[name] = n
    return out
