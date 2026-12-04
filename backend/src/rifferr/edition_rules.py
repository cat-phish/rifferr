"""Loading the edition rules file (F-EDITION-COMPARE EDITION-COMPARE-2, -2a)."""

from __future__ import annotations

import os
import posixpath
from collections.abc import Collection
from pathlib import Path

from ruamel.yaml import YAML, YAMLError

from rifferr.core.editions import EditionRules, EditionRulesError, fact_names


def load_rules(profile_dir: Path, path: str, folder_facts: Collection[str]) -> EditionRules:
    """The rules file ``path``, relative to the profile folder and inside it. ``guidance``
    becomes relative to the profile folder, where the AI runtime reads it. A ``fact:``
    naming a folder fact not in ``folder_facts`` is an error (EDITION-COMPARE-2a)."""
    base = os.path.realpath(profile_dir)
    real = os.path.realpath(profile_dir / path)
    if os.path.commonpath([real, base]) != base:
        raise EditionRulesError(f"editions rules {path!r} leaves the profile folder")
    try:
        data = YAML(typ="safe").load(Path(real).read_text(encoding="utf-8"))
    except (OSError, YAMLError) as exc:
        raise EditionRulesError(f"editions rules {path!r}: {exc}") from None
    rules = EditionRules.from_mapping(data, path)
    if rules.guidance:
        guidance = posixpath.normpath(posixpath.join(posixpath.dirname(path), rules.guidance))
        rules = rules.model_copy(update={"guidance": guidance})
    unknown = sorted(fact_names(rules) - set(folder_facts))
    if unknown:
        raise EditionRulesError(
            f"{path}: fact {', '.join(unknown)} is not in the beets config's rifferr.folder_facts"
        )
    return rules
