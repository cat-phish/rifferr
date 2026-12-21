"""Verified file copies and moves on the local filesystem (S-LIBRARY-MOVE).

Shared by backends that keep music in ordinary files. Never overwrites: the final name
is created with ``link``, which fails if it exists. Never removes a source before the
destination is verified against the journaled size and SHA-256 (LIBRARY-MOVE-8).
"""

from __future__ import annotations

import contextlib
import errno
import hashlib
import os
import posixpath
import shutil
import stat
from collections.abc import Callable, Mapping, Sequence

from rifferr.backends.base import FileMoveError
from rifferr.core.changeset import FileEffect
from rifferr.core.folder_facts import MAX_BYTES, MAX_DEPTH, FolderFact, album_folder, count
from rifferr.core.triggers import fingerprint

CHUNK = 1 << 20
#: Temporary copies are hidden files beside the destination, removed by recovery.
TMP_SUFFIX = ".rifferr-part"


_hash_cache: dict[tuple[str, int, int, int, int, int], str] = {}
_HASH_CACHE_MAX = 4096


def folder_fingerprint(folder: str) -> str:
    """Fingerprint of an album folder's files (F-TRIGGERS rule), to detect changes."""
    files: list[tuple[str, int, int]] = []
    for root, _dirs, names in os.walk(folder):
        for name in names:
            full = os.path.join(root, name)
            try:
                st = os.stat(full)
            except OSError:
                continue
            files.append((os.path.relpath(full, folder), st.st_size, st.st_mtime_ns))
    return fingerprint(files) or ""


def stat_hash(path: str) -> tuple[int, str] | None:
    """(size, sha256) of a regular file, or None.

    The digest is remembered for the file's inode as ``stat`` shows it, so a move's
    verify right after planning doesn't read the file a second time (LIBRARY-MOVE-8).
    The key includes ``st_ctime_ns``: the kernel sets it on every write and programs
    can't set it back (unlike the mtime, which some taggers restore), so a file that
    changed in any way is read and hashed again."""
    try:
        st = os.stat(path)
    except OSError:
        return None
    if not stat.S_ISREG(st.st_mode):
        return None
    key = (path, st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)
    cached = _hash_cache.get(key)
    if cached is not None:
        return st.st_size, cached
    size, digest = _read_hash(path)
    if len(_hash_cache) >= _HASH_CACHE_MAX:
        _hash_cache.clear()
    _hash_cache[key] = digest  # a write during the read moves the ctime: never a hit
    return size, digest


def _read_hash(path: str) -> tuple[int, str]:
    digest = hashlib.sha256()
    size = 0
    with open(path, "rb") as f:
        while chunk := f.read(CHUNK):
            digest.update(chunk)
            size += len(chunk)
    return size, digest.hexdigest()


def stat_size(path: str) -> tuple[int, str] | None:
    """(size, all-zero digest) of a regular file, or None, reading no file: for move
    previews, whose plans are never journaled or applied (ARTIST-VARIANTS-12b)."""
    try:
        st = os.stat(path)
    except OSError:
        return None
    return (st.st_size, "0" * 64) if stat.S_ISREG(st.st_mode) else None


def sha256(path: str) -> str | None:
    info = stat_hash(path)
    return None if info is None else info[1]


def list_files(folder: str, depth: int | None = None) -> list[str]:
    """Regular files below ``folder``, relative, ``/``-separated. Symlinks are skipped.
    ``depth`` limits the subfolder levels searched (0: ``folder`` itself only)."""
    out: list[str] = []
    for root, dirs, files in os.walk(folder):
        level = 0 if root == folder else os.path.relpath(root, folder).count(os.sep) + 1
        if depth is not None and level >= depth:
            dirs[:] = []
        dirs[:] = [d for d in dirs if not os.path.islink(os.path.join(root, d))]
        for name in files:
            full = os.path.join(root, name)
            if os.path.islink(full) or not os.path.isfile(full) or name.endswith(TMP_SUFFIX):
                continue
            out.append(os.path.relpath(full, folder).replace(os.sep, "/"))
    return out


def read_head(folder: str, relative: str, limit: int) -> bytes:
    """At most ``limit`` bytes of the regular file ``relative`` inside ``folder``. A symlink
    or a path that resolves outside ``folder`` raises OSError (FOLDER-FACTS-3)."""
    path = os.path.join(folder, relative)
    real, root = os.path.realpath(path), os.path.realpath(folder)
    if os.path.commonpath([real, root]) != root:
        raise OSError(errno.EACCES, "outside the album folder")
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    with os.fdopen(fd, "rb") as f:
        if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
            raise OSError(errno.EINVAL, "not a regular file")
        return f.read(limit)


def tmp_path(dst: str) -> str:
    head, name = posixpath.split(dst)
    return posixpath.join(head, f".{name}{TMP_SUFFIX}")


def _verified(path: str, effect: FileEffect) -> bool:
    return stat_hash(path) == (effect.size, effect.sha256)


def _fsync_dir(folder: str) -> None:
    with contextlib.suppress(OSError):
        fd = os.open(folder, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def copy_file(effect: FileEffect) -> FileEffect:
    """``planned`` -> ``copied`` (or ``done`` for a same-filesystem move)."""
    src, dst = effect.src, effect.dst
    if os.path.lexists(dst):
        raise FileMoveError(f"{dst} already exists")
    if not _verified(src, effect):
        raise FileMoveError(f"{src} is missing or changed since it was planned")
    folder = posixpath.dirname(dst)
    try:
        os.makedirs(folder, exist_ok=True)
    except OSError as exc:
        # makedirs fails on the first folder it can't make, which may be a parent of `folder`
        refused = exc.filename or folder
        where = "" if refused == folder else f" (refused at {refused})"
        raise FileMoveError(f"can't create {folder}{where}: {exc.strerror}") from exc
    if effect.mode == "move":
        try:
            os.link(src, dst)  # same filesystem: atomic, and never overwrites
        except OSError as exc:
            if exc.errno == errno.EEXIST:
                raise FileMoveError(f"{dst} already exists") from exc
        else:
            _fsync_dir(folder)
            os.unlink(src)
            _fsync_dir(posixpath.dirname(src))
            return effect.model_copy(update={"state": "done"})
    tmp = tmp_path(dst)
    try:
        with open(src, "rb") as fi, open(tmp, "xb") as fo:
            shutil.copyfileobj(fi, fo, CHUNK)
            fo.flush()
            os.fsync(fo.fileno())
        shutil.copystat(src, tmp)
        if not _verified(tmp, effect):
            raise FileMoveError(f"the copy of {src} doesn't match it")
        os.link(tmp, dst)  # fails if dst appeared meanwhile: no overwrite
        os.unlink(tmp)
        _fsync_dir(folder)
    except OSError as exc:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        if exc.errno == errno.EEXIST:
            raise FileMoveError(f"{dst} already exists") from exc
        raise FileMoveError(f"copying {src}: {exc.strerror or exc}") from exc
    except FileMoveError:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise
    return effect.model_copy(update={"state": "copied"})


def remove_source(effect: FileEffect) -> FileEffect:
    """``copied`` -> ``done``: removes ``src`` only once ``dst`` is verified."""
    if not _verified(effect.dst, effect):
        raise FileMoveError(f"{effect.dst} is missing or doesn't match; {effect.src} is kept")
    try:
        os.unlink(effect.src)
    except FileNotFoundError:
        pass
    except OSError as exc:
        raise FileMoveError(f"removing {effect.src}: {exc.strerror}") from exc
    _fsync_dir(posixpath.dirname(effect.src))
    return effect.model_copy(update={"state": "done"})


def reconcile_file(effect: FileEffect) -> FileEffect:
    """A file's state after a crash, from the filesystem (LIBRARY-MOVE-12)."""
    with contextlib.suppress(FileNotFoundError):
        os.unlink(tmp_path(effect.dst))
    if not _verified(effect.dst, effect):
        return effect.model_copy(update={"state": "planned"})
    state = "copied" if os.path.lexists(effect.src) else "done"
    return effect.model_copy(update={"state": state})


def remove_emptied_folders(sources: list[str], roots: list[str]) -> list[str]:
    """Remove the folders ``sources`` (moved-away files) left empty (LIBRARY-MOVE-11): each
    source's own folder, then its parents while they are inside one of ``roots`` (the
    library folders). Never a root, never a folder with anything left in it. Returns the
    removed folders."""
    real_roots = {os.path.realpath(r) for r in roots}
    candidates: set[str] = set()
    for src in sources:
        folder = os.path.realpath(posixpath.dirname(src))
        candidates.add(folder)
        parent = posixpath.dirname(folder)
        while parent != folder and any(parent.startswith(r + "/") for r in real_roots):
            candidates.add(parent)
            folder, parent = parent, posixpath.dirname(parent)
    removed: list[str] = []
    for folder in sorted(candidates - real_roots, key=lambda p: (-p.count("/"), p)):
        try:
            os.rmdir(folder)  # only ever removes an empty folder
        except OSError:
            continue  # not empty, gone, busy (a mount point): leave it
        removed.append(folder)
    return removed


# -- folder facts (C-FOLDER-FACTS) -------------------------------------------------------

_fact_cache: dict[tuple[object, ...], dict[str, int]] = {}
_FACT_CACHE_MAX = 512


def folder_fact_counts(
    facts: Mapping[str, FolderFact],
    item_paths: Sequence[str],
    note: Callable[[str], None] = lambda _: None,
) -> dict[str, int]:
    """Each folder fact's count for the album whose items are ``item_paths``: files in its
    folder and up to MAX_DEPTH levels below, audio left out (FOLDER-FACTS-2, -3, -6).
    Cached on the folder's listing (names, sizes, mtimes), so an unchanged folder is read
    once."""
    if not facts:
        return {}
    folder = album_folder(item_paths)
    if folder is None or not os.path.isdir(folder):
        return dict.fromkeys(facts, 0)
    audio = {os.path.relpath(p, folder).replace(os.sep, "/") for p in item_paths}
    files = [f for f in list_files(folder, depth=MAX_DEPTH) if f not in audio]
    listing: list[tuple[str, int, int]] = []
    for rel in files:
        with contextlib.suppress(OSError):
            st = os.stat(os.path.join(folder, rel), follow_symlinks=False)
            listing.append((rel, st.st_size, st.st_mtime_ns))
    key = (folder, tuple(sorted((n, f.glob, f.contains) for n, f in facts.items())), *listing)
    cached = _fact_cache.get(key)
    if cached is not None:
        return dict(cached)
    counts = count(facts, files, lambda rel: read_head(folder, rel, MAX_BYTES), note)
    if len(_fact_cache) >= _FACT_CACHE_MAX:
        _fact_cache.clear()
    _fact_cache[key] = counts
    return dict(counts)
