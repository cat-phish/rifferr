"""Edition verdicts for duplicate import decisions (F-EDITION-COMPARE).

Gathers one ``EditionFacts`` per copy, read-only and bounded (EDITION-COMPARE-4), and runs
the pure ``compare`` with the profile's rules (EDITION-COMPARE-6).
"""

from __future__ import annotations

import fnmatch
import os
import posixpath
from collections.abc import Callable, Sequence
from pathlib import Path

from ruamel.yaml import YAML, YAMLError

from rifferr.backends.base import LibraryBackend
from rifferr.backends.localfs import folder_fact_counts, list_files, read_head
from rifferr.core.editions import (
    FOLDER_NOT_FOUND,
    MAX_LOG_BYTES,
    MAX_LOG_FILES,
    NEW,
    EditionFacts,
    EditionRules,
    EditionRulesError,
    EditionVerdict,
    compare,
    fact_names,
)
from rifferr.core.folder_facts import MAX_DEPTH, album_folder, decode
from rifferr.core.imports import ImportDecision
from rifferr.core.snapshot import AlbumSnapshot, FieldValue, label

#: File names listed per copy; enough for any album folder, bounded for odd ones.
MAX_FILES = 500


def load_rules(profile_dir: Path, path: str) -> EditionRules:
    """``editions.rules``, relative to the profile folder and inside it."""
    base = os.path.realpath(profile_dir)
    real = os.path.realpath(profile_dir / path)
    if os.path.commonpath([real, base]) != base:
        raise EditionRulesError(f"editions rules {path!r} leaves the profile folder")
    try:
        data = YAML(typ="safe").load(Path(real).read_text(encoding="utf-8"))
    except (OSError, YAMLError) as exc:
        raise EditionRulesError(f"editions rules {path!r}: {exc}") from None
    return EditionRules.from_mapping(data, path)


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


Counts = Callable[[Sequence[str]], dict[str, int]]


def _album_facts(album: AlbumSnapshot, rules: EditionRules, counts: Counts) -> EditionFacts:
    paths = [i.path for i in album.items]
    folder = album_folder(paths)
    files, logs, notes = folder_contents(folder, rules)
    return EditionFacts(
        facts=counts(paths),
        copy=album.id,
        label=label(album),
        folder=posixpath.basename(folder) if folder else None,
        fields=dict(album.fields),
        items=[dict(i.fields) for i in album.items],
        files=files,
        logs=logs,
        notes=notes,
    )


def _new_facts(decision: ImportDecision, rules: EditionRules, counts: Counts) -> EditionFacts:
    files, logs, notes = folder_contents(decision.path, rules)
    fields: dict[str, FieldValue] = {}
    if decision.candidates:  # the match the duplicate was found for
        c = decision.candidates[0]
        found: dict[str, FieldValue] = {
            "albumartist": c.artist,
            "album": c.album,
            "year": c.year,
            "label": c.label,
            "catalognum": c.catalognum,
            "media": c.media,
            "country": c.country,
        }
        fields = {k: v for k, v in found.items() if v not in (None, "")}
    items: list[dict[str, FieldValue]] = [
        {**i.tags, "format": i.format, "length": i.length} for i in decision.items
    ]
    if "album" not in fields and items and isinstance(items[0].get("album"), str):
        fields["album"] = items[0]["album"]
    name = posixpath.basename(decision.path.rstrip("/")) or decision.path
    return EditionFacts(
        facts=counts([i.path for i in decision.items]),
        copy=NEW,
        label=name,
        folder=name,
        fields=fields,
        items=items,
        files=files,
        logs=logs,
        notes=notes,
    )


Gathered = tuple[EditionRules, list[EditionFacts]]


def gather(
    decision: ImportDecision,
    profile_dir: Path,
    rules_path: str,
    backend: LibraryBackend,
) -> Gathered | EditionVerdict:
    """The rules and one ``EditionFacts`` per copy, the new folder first; a rules problem
    comes back as a verdict with ``error`` (EDITION-COMPARE-4, -6)."""
    try:
        rules = load_rules(profile_dir, rules_path)
    except EditionRulesError as exc:
        return EditionVerdict(error=str(exc))
    if rules.guidance:  # relative to the rules file; the AI runtime reads from the profile
        guidance = posixpath.normpath(posixpath.join(posixpath.dirname(rules_path), rules.guidance))
        rules = rules.model_copy(update={"guidance": guidance})
    # EDITION-COMPARE-2a: `fact:` counts the beets config's folder facts, one word list
    specs = backend.folder_fact_specs()
    wanted = fact_names(rules)
    unknown = sorted(wanted - specs.keys())
    if unknown:
        return EditionVerdict(
            error=f"{rules_path}: fact {', '.join(unknown)} is not in the beets config's "
            "rifferr.folder_facts"
        )
    used = {n: specs[n] for n in wanted}
    notes: list[str] = []

    def counts(paths: Sequence[str]) -> dict[str, int]:
        return folder_fact_counts(used, paths, notes.append) if used else {}

    copies = [
        _new_facts(decision, rules, counts),
        *(_album_facts(a, rules, counts) for a in decision.duplicates),
    ]
    return rules, copies


def verdict(
    decision: ImportDecision,
    profile_dir: Path,
    rules_path: str | None,
    backend: LibraryBackend,
) -> EditionVerdict | None:
    """The rules verdict for a duplicate decision; None without rules. A rules problem is
    the verdict's ``error``, never a failed decision (EDITION-COMPARE-6)."""
    if decision.kind != "duplicate" or not rules_path:
        return None
    found = gather(decision, profile_dir, rules_path, backend)
    if isinstance(found, EditionVerdict):
        return found
    rules, copies = found
    return compare(copies, rules)
