"""Edition verdicts for duplicate import decisions (F-EDITION-COMPARE).

Gathers one ``EditionFacts`` per copy, read-only and bounded (EDITION-COMPARE-4), and runs
the pure ``compare`` with the profile's rules (EDITION-COMPARE-6).
"""

from __future__ import annotations

import posixpath
from collections.abc import Mapping
from pathlib import Path

from rifferr.backends.base import LibraryBackend
from rifferr.backends.edition_facts import fact_counts, folder_contents
from rifferr.core.editions import (
    NEW,
    EditionFacts,
    EditionRules,
    EditionRulesError,
    EditionVerdict,
    compare,
)
from rifferr.core.folder_facts import FolderFact
from rifferr.core.imports import ImportDecision
from rifferr.core.snapshot import FieldValue
from rifferr.edition_rules import load_rules

Gathered = tuple[EditionRules, list[EditionFacts]]


def _new_facts(
    decision: ImportDecision, rules: EditionRules, specs: Mapping[str, FolderFact]
) -> EditionFacts:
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
        facts=fact_counts(rules, specs, [i.path for i in decision.items]),
        copy=NEW,
        label=name,
        folder=name,
        fields=fields,
        items=items,
        files=files,
        logs=logs,
        notes=notes,
    )


def gather(
    decision: ImportDecision,
    profile_dir: Path,
    rules_path: str,
    backend: LibraryBackend,
) -> Gathered | EditionVerdict:
    """The rules and one ``EditionFacts`` per copy, the new folder first; a rules problem
    comes back as a verdict with ``error`` (EDITION-COMPARE-4, -6)."""
    specs = backend.folder_fact_specs()
    try:
        rules = load_rules(profile_dir, rules_path, specs)
    except EditionRulesError as exc:
        return EditionVerdict(error=str(exc))
    copies = [
        _new_facts(decision, rules, specs),
        *(backend.edition_facts(a, rules) for a in decision.duplicates),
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
