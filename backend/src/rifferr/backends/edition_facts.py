"""Facts about a copy's folder for edition compare (F-EDITION-COMPARE EDITION-COMPARE-4).

Read-only and bounded, never outside the album folder. Shared by the backends'
``edition_facts`` and the worker, which also gathers them for a folder not yet imported.
"""

from __future__ import annotations

import fnmatch
import os
import posixpath
from collections.abc import Mapping, Sequence

from rifferr.backends.localfs import folder_fact_counts, list_files, read_head
from rifferr.core.editions import (
    FOLDER_NOT_FOUND,
    MAX_LOG_BYTES,
    MAX_LOG_FILES,
    EditionFacts,
    EditionRules,
    fact_names,
)
from rifferr.core.folder_facts import MAX_DEPTH, FolderFact, album_folder, decode
from rifferr.core.snapshot import AlbumSnapshot, label

#: File names listed per copy; enough for any album folder, bounded for odd ones.
MAX_FILES = 500


def folder_contents(
    folder: str | None, rules: EditionRules
) -> tuple[list[str], dict[str, str], list[str]]:
    """File names, log texts and notes for one copy's folder (EDITION-COMPARE-4)."""
    if folder is None or not os.path.isdir(folder):
        return [], {}, [FOLDER_NOT_FOUND]
    files = sorted(list_files(folder, depth=MAX_DEPTH))[:MAX_FILES]
    logs: dict[str, str] = {}
    notes: list[str] = []
    for rel in files:
        if len(logs) >= MAX_LOG_FILES:
            break
        if any(fnmatch.fnmatch(posixpath.basename(rel).lower(), g.lower()) for g in rules.logs):
            try:
                logs[rel] = decode(read_head(folder, rel, MAX_LOG_BYTES))
            except OSError as exc:
                notes.append(f"{rel}: {exc.strerror or exc}")
    return files, logs, notes


def fact_counts(
    rules: EditionRules, specs: Mapping[str, FolderFact], item_paths: Sequence[str]
) -> dict[str, int]:
    """The folder facts the rules' ``fact:`` conditions name (EDITION-COMPARE-2a); names
    the beets config lacks count 0 (the caller reports them)."""
    used = {n: specs[n] for n in fact_names(rules) if n in specs}
    return folder_fact_counts(used, item_paths) if used else {}


def album_edition_facts(
    album: AlbumSnapshot, rules: EditionRules, specs: Mapping[str, FolderFact]
) -> EditionFacts:
    """One library album as a copy to compare."""
    paths = [i.path for i in album.items]
    folder = album_folder(paths)
    files, logs, notes = folder_contents(folder, rules)
    return EditionFacts(
        copy=album.id,
        label=label(album),
        folder=posixpath.basename(folder) if folder else None,
        fields=dict(album.fields),
        items=[dict(i.fields) for i in album.items],
        files=files,
        logs=logs,
        facts=fact_counts(rules, specs, paths),
        notes=notes,
    )
