"""Parsed rules and memory files, reused while the file is unchanged.

A file is parsed again when its ``(mtime_ns, size)`` changes. Code that writes one of these
files calls ``forget`` afterwards, so its own write is seen even when the stamp would not
change (a coarse clock, the same size).
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path


class FileCache[T]:
    def __init__(self, load: Callable[[Path], T]) -> None:
        self._load = load
        self._entries: dict[Path, tuple[tuple[int, int, int], T]] = {}

    def get(self, path: Path) -> T:
        """``load(path)``, or the value from the last load if the file is unchanged.
        Raises ``FileNotFoundError`` when the file is missing."""
        st = path.stat()
        stamp = (st.st_mtime_ns, st.st_size, st.st_ino)
        hit = self._entries.get(path)
        if hit is not None and hit[0] == stamp:
            return hit[1]
        value = self._load(path)
        self._entries[path] = (stamp, value)
        return value

    def forget(self, path: Path) -> None:
        self._entries.pop(path, None)
