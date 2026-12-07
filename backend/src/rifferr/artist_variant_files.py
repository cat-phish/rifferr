"""The artist-variant rules and memory files (F-ARTIST-VARIANTS ARTIST-VARIANTS-1, -13).

The rules file is named by ``rifferr.artist_variants`` in the beets config; its
``memory:`` file sits next to it. Both are plain YAML a person may edit; the memory file is
round-tripped with ruamel.yaml so comments and order survive.

    different:
      - [Hank Williams, Hank Williams Jr.]
    preferred:
      merle haggard & the strangers: Merle Haggard & The Strangers
"""

from __future__ import annotations

import io
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from pydantic import ValidationError
from ruamel.yaml import YAML, YAMLError
from ruamel.yaml.comments import CommentedMap, CommentedSeq

from rifferr.core.artist_variants import VariantMemory, VariantRules
from rifferr.file_cache import FileCache
from rifferr.profile_store import atomic_write


class VariantFileError(ValueError):
    """A rules or memory file can't be read or written."""


def _read_rules(path: Path) -> VariantRules:
    try:
        data: Any = YAML(typ="safe").load(path.read_text(encoding="utf-8"))
        return VariantRules.model_validate(data or {})
    except FileNotFoundError:
        raise
    except (OSError, YAMLError) as exc:
        raise VariantFileError(f"artist variants file {path}: {exc}") from None
    except ValidationError as exc:
        problems = "; ".join(
            f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in exc.errors()
        )
        raise VariantFileError(f"artist variants file {path}: {problems}") from None


_rules = FileCache(_read_rules)


def load_rules(path: Path) -> VariantRules | None:
    """The rules in ``path`` (re-read when it changes); None when the file is missing."""
    try:
        return _rules.get(path)
    except FileNotFoundError:
        return None


def memory_path(rules_path: Path, rules: VariantRules) -> Path | None:
    """The memory file next to the rules file; None when the rules name none."""
    if rules.memory is None:
        return None
    path = Path(rules.memory)
    if path.is_absolute() or ".." in path.parts:
        raise VariantFileError(f"artist variants memory {rules.memory!r}: give a plain file name")
    return rules_path.parent / path


def _load_doc(path: Path) -> CommentedMap:
    if not path.is_file():
        return CommentedMap()
    try:
        doc: Any = YAML().load(path.read_text(encoding="utf-8"))
    except (OSError, YAMLError) as exc:
        raise VariantFileError(f"artist variants memory {path.name}: {exc}") from None
    if doc is None:
        return CommentedMap()
    if not isinstance(doc, CommentedMap):
        raise VariantFileError(f"artist variants memory {path.name} is not a mapping")
    return doc


def _read_memory(path: Path) -> VariantMemory:
    doc = _load_doc(path)
    try:
        return VariantMemory.model_validate(
            {"different": doc.get("different") or [], "preferred": doc.get("preferred") or {}}
        )
    except ValidationError as exc:
        raise VariantFileError(f"artist variants memory {path.name}: {exc}") from None


_memory = FileCache(_read_memory)


def load_memory(path: Path | None) -> VariantMemory:
    if path is None:
        return VariantMemory()
    try:
        return _memory.get(path).model_copy(deep=True)  # a copy: callers may change it
    except FileNotFoundError:
        return VariantMemory()


def edit_memory(
    path: Path,
    rules: VariantRules,
    *,
    different: Iterable[tuple[str, str]] = (),
    preferred: Mapping[str, str] = {},
    remove: bool = False,
) -> list[str]:
    """Add (or, with ``remove``, take back) pairs and preferred spellings
    (ARTIST-VARIANTS-13, -15). Pairs compare by spelling key, in either order; a preferred
    entry is removed only while it still holds the given spelling ("" removes any).
    Returns one line per change."""
    doc = _load_doc(path)
    pairs: Any = doc.get("different")
    if pairs is None:
        pairs = CommentedSeq()
    if not isinstance(pairs, list):
        raise VariantFileError(f"artist variants memory {path.name}: different is not a list")
    chosen: Any = doc.get("preferred")
    if chosen is None:
        chosen = CommentedMap()
    if not isinstance(chosen, dict):
        raise VariantFileError(f"artist variants memory {path.name}: preferred is not a mapping")
    lines: list[str] = []

    def keys(a: str, b: str) -> set[str]:
        return {rules.key(a), rules.key(b)}

    for a, b in different:
        hits = [
            i
            for i, p in enumerate(pairs)  # pyright: ignore[reportUnknownVariableType, reportUnknownArgumentType]
            if isinstance(p, list) and len(p) == 2 and keys(str(p[0]), str(p[1])) == keys(a, b)  # pyright: ignore[reportUnknownArgumentType]
        ]
        if remove:
            for i in reversed(hits):
                del pairs[i]
            if hits:
                lines.append(f"{path.name}: forgot {a!r} / {b!r} are different artists")
        elif not hits:
            pair = CommentedSeq([a, b])
            pair.fa.set_flow_style()
            pairs.append(pair)
            lines.append(f"{path.name}: remembered {a!r} / {b!r} as different artists")
    for key, spelling in preferred.items():
        current = chosen.get(key)
        if remove:
            if current is not None and (not spelling or str(current) == spelling):
                del chosen[key]
                lines.append(f"{path.name}: forgot the spelling {current!r} for {key!r}")
        elif current != spelling:
            chosen[key] = spelling
            lines.append(f"{path.name}: remembered the spelling {spelling!r} for {key!r}")
    if not lines:
        return []
    if pairs:
        doc["different"] = pairs
    else:
        doc.pop("different", None)
    if chosen:
        doc["preferred"] = chosen
    else:
        doc.pop("preferred", None)
    out = io.StringIO()
    YAML().dump(doc, out)
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(path, out.getvalue().encode("utf-8"))
    _memory.forget(path)
    return lines
