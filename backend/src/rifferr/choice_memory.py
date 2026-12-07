"""Remembered choices of ``tags.choose`` steps (F-CHOICE-MEMORY CHOICE-MEMORY-3 to -6).

<profile>/rules/<name>.yaml

    remembered:
      Post Malone: {Country: 1, Hip Hop: 5}   # the last entry was chosen most recently

Each decision adds one to ``<by value> -> <label>`` and moves that entry last; undoing it
takes the one back off. Round-tripped with ruamel.yaml so comments and order survive.
"""

from __future__ import annotations

import io
from pathlib import Path

from ruamel.yaml import YAML, YAMLError
from ruamel.yaml.comments import CommentedMap

from rifferr.choice_rules import RulesError
from rifferr.file_cache import FileCache
from rifferr.profile_store import atomic_write

#: label -> count, in file order (the last one was chosen most recently)
Counts = dict[str, int]


def _load_doc(path: Path) -> CommentedMap:
    if not path.is_file():
        return CommentedMap()
    yaml = YAML()
    try:
        doc = yaml.load(path.read_text(encoding="utf-8"))
    except (OSError, YAMLError) as exc:
        raise RulesError(f"remember file {path.name}: {exc}") from None
    if doc is None:
        return CommentedMap()
    if not isinstance(doc, CommentedMap):
        raise RulesError(f"remember file {path.name} is not a mapping")
    return doc


def _section(doc: CommentedMap, path: Path) -> CommentedMap:
    section = doc.get("remembered")
    if section is None:
        section = CommentedMap()
        doc["remembered"] = section
    if not isinstance(section, CommentedMap):
        raise RulesError(f"remember file {path.name}: remembered is not a mapping")
    return section


def _counts(raw: object) -> Counts:
    if not isinstance(raw, dict):
        return {}
    out: Counts = {}
    for label, count in raw.items():  # pyright: ignore[reportUnknownVariableType]
        if isinstance(count, int) and not isinstance(count, bool) and count > 0:
            out[str(label)] = count  # pyright: ignore[reportUnknownArgumentType]
    return out


def _read_memory(path: Path) -> dict[str, Counts]:
    doc = _load_doc(path)
    section = doc.get("remembered")
    if not isinstance(section, dict):
        return {}
    return {str(k): _counts(v) for k, v in section.items()}  # pyright: ignore[reportUnknownVariableType, reportUnknownArgumentType]


_memory = FileCache(_read_memory)


def load_memory(path: Path) -> dict[str, Counts]:
    """Every remembered value with its counts; a missing file remembers nothing."""
    try:
        memory = _memory.get(path)
    except OSError:  # missing, as ``_load_doc`` treats a path that is not a file
        return {}
    return {value: dict(counts) for value, counts in memory.items()}  # callers may change it


def lookup(memory: dict[str, Counts], value: str) -> Counts:
    """The counts remembered for ``value``, matched ignoring case (CHOICE-MEMORY-6)."""
    wanted = value.casefold()
    for key, counts in memory.items():
        if key.casefold() == wanted:
            return counts
    return {}


def favourite(counts: Counts) -> str | None:
    """The most-counted label; on a tie, the one chosen most recently (CHOICE-MEMORY-5)."""
    best: str | None = None
    for label, count in counts.items():  # later entries win ties
        if best is None or count >= counts[best]:
            best = label
    return best


def _key(section: CommentedMap, value: str) -> str:
    wanted = value.casefold()
    return next((str(k) for k in section if str(k).casefold() == wanted), value)


def record(path: Path, value: str, label: str, delta: int) -> str:
    """Add ``delta`` (+1 a decision, -1 its undo) to ``value -> label`` and write the file.
    +1 moves the entry last; an entry at zero is removed, and a value left without
    entries too (CHOICE-MEMORY-4). Returns a line saying what changed."""
    doc = _load_doc(path)
    section = _section(doc, path)
    key = _key(section, value)
    raw = section.get(key)
    entries = CommentedMap()
    if isinstance(raw, dict):
        entries.update(_counts(raw))  # pyright: ignore[reportUnknownMemberType]
    count = int(entries.pop(label, 0)) + delta  # pyright: ignore[reportUnknownArgumentType]
    if count > 0:
        entries[label] = count  # last: chosen most recently
    if entries:
        entries.fa.set_flow_style()
        section[key] = entries
    elif key in section:
        del section[key]
    out = io.StringIO()
    YAML().dump(doc, out)
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(path, out.getvalue().encode("utf-8"))
    _memory.forget(path)
    if delta > 0:
        return f"{path.name}: remembered {label!r} for {key!r} ({count})"
    return f"{path.name}: forgot one {label!r} for {key!r} ({max(count, 0)} left)"


def replace_memory(path: Path, memory: dict[str, Counts]) -> None:
    """Write ``memory`` as the file's whole ``remembered`` section, in the given order
    (CHOICE-MEMORY-8c). Comments outside the section and on values that stay are kept;
    counts below one are dropped."""
    doc = _load_doc(path)
    section = _section(doc, path)
    for key in [k for k in section if str(k) not in memory]:
        del section[key]
    for value, counts in memory.items():
        entries = CommentedMap()
        entries.update({label: n for label, n in counts.items() if n > 0})  # pyright: ignore[reportUnknownMemberType]
        if not entries:
            section.pop(value, None)
            continue
        entries.fa.set_flow_style()
        section.pop(value, None)  # re-added last: the editor's order wins
        section[value] = entries
    out = io.StringIO()
    YAML().dump(doc, out)
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(path, out.getvalue().encode("utf-8"))
    _memory.forget(path)
