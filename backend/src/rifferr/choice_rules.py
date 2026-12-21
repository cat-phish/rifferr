"""Rules files of ``tags.choose`` steps (S-TAGS-CHOOSE TAGS-CHOOSE-8 to -10).

<profile>/rules/<name>.yaml

A rules file lists options as data: each rule has a label, a backend query (a beets
query) and tag-script actions. ``fallback`` turns values no rule matches into options
through a template. ``learn`` appends rules, round-tripped with ruamel.yaml so comments
and order survive.
"""

from __future__ import annotations

import io
import logging
import os
import re
import shlex
import threading
from pathlib import Path
from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from ruamel.yaml import YAML, YAMLError
from ruamel.yaml.comments import CommentedMap, CommentedSeq

from rifferr.core.changeset import FieldName
from rifferr.core.choices import LearnedRule, LearnSettings
from rifferr.core.snapshot import FieldValue
from rifferr.file_cache import FileCache
from rifferr.profile_store import atomic_write
from rifferr.tagscript.models import Action, SetAction, script_path_problem

RULES_DIR = "rules"
#: ``{{ value }}`` (a fallback template) and ``{{ choice }}`` (fallback actions).
PLACEHOLDER = re.compile(r"\{\{\s*(value|choice)\s*\}\}")


class RulesError(ValueError):
    """The rules file can't be found, read or used."""


class Rule(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    label: str = Field(min_length=1)
    when: str | None = Field(
        default=None,
        min_length=1,
        description="Backend query (a beets query). Without it the rule is a known value: "
        "suggested while typing a custom value, never ranked or offered (TAGS-CHOOSE-8)",
    )
    actions: Annotated[list[Action], Field(min_length=1)]
    description: str | None = Field(
        default=None,
        max_length=500,
        description="What this label means; shown in review and sent to the AI (AI-SUGGEST-3)",
    )


class Fallback(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    template: str = Field(min_length=1, description="Beets template; {{ value }} is the value")
    actions: Annotated[list[dict[str, Any]], Field(min_length=1)] = Field(
        description="Tag-script actions; {{ choice }} is the template's result"
    )
    only_labels: bool = Field(
        default=False,
        description="Offer a template result only when it equals a rule's label, rules "
        "without when included (TAGS-CHOOSE-9, B-234)",
    )


class RulesFile(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    target: FieldName | None = Field(default=None, description="What the actions set")
    rules: list[Rule] = Field(default_factory=list[Rule])
    fallback: Fallback | None = None


def rules_dir(profile_dir: Path) -> Path:
    return profile_dir / RULES_DIR


def resolve_rules(profile_dir: Path, path: str, *, must_exist: bool = True) -> Path:
    """The file ``path`` names under ``rules/``; one that leaves the folder, lexically or
    through a symlink, is an error (S-TAGS-CHOOSE Security & safety). A ``remember`` file
    may not exist yet (``must_exist=False``, CHOICE-MEMORY-6)."""
    problem = script_path_problem(path)
    if problem:
        raise RulesError(f"rules file {path!r}: {problem.replace('scripts/', 'rules/')}")
    base = rules_dir(profile_dir)
    real_base = Path(os.path.realpath(base))
    real = Path(os.path.realpath(base / path))
    if not real.is_relative_to(real_base):
        raise RulesError(f"rules file {path!r} leaves the profile's rules/ folder")
    if must_exist and not real.is_file():
        raise RulesError(f"rules file {path!r} not found in {base}")
    return real


def _read_rules(path: Path, *, discovery: bool = False) -> RulesFile:
    try:
        data = YAML(typ="safe").load(path.read_text(encoding="utf-8"))
        if discovery and (not isinstance(data, dict) or "target" not in data):
            return RulesFile()
        return RulesFile.model_validate(data or {})
    except (OSError, UnicodeError, YAMLError) as exc:
        raise RulesError(f"rules file {path.name}: {exc}") from None
    except ValidationError as exc:
        problems = "; ".join(
            f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in exc.errors()
        )
        raise RulesError(f"rules file {path.name}: {problems}") from None


_rules = FileCache(_read_rules)


def load_rules(path: Path) -> RulesFile:
    """The rules in ``path``, parsed again only when the file changes."""
    try:
        return _rules.get(path)
    except OSError as exc:  # missing or unreadable
        raise RulesError(f"rules file {path.name}: {exc}") from None


def _discover(path: Path) -> RulesFile:
    try:
        return _read_rules(path, discovery=True)
    except RulesError:
        # Cache failures too, so typing more characters doesn't repeat the warning.
        logging.getLogger(__name__).warning("Skipping invalid choice rules file %s", path)
        return RulesFile()


_discovered = FileCache(_discover)
_discovery_lock = threading.Lock()


def suggestion_labels(profile_dir: Path, field: str, q: str) -> list[str]:
    base = rules_dir(profile_dir)
    if not base.resolve().is_relative_to(profile_dir.resolve()):
        return []
    needle = q.casefold()
    labels: dict[str, None] = {}
    for path in sorted(base.rglob("*")):
        if path.suffix.lower() not in (".yaml", ".yml"):
            continue
        try:
            resolved = resolve_rules(profile_dir, path.relative_to(base).as_posix())
            with _discovery_lock:
                rules = _discovered.get(resolved)
        except (OSError, RulesError):
            continue
        if rules.target == field:
            for rule in rules.rules:
                if needle in rule.label.casefold():
                    labels[rule.label] = None
    return list(labels)


def substitute(value: Any, name: str, text: str) -> Any:
    """``{{ name }}`` replaced by ``text`` in every string of ``value``."""
    if isinstance(value, str):
        return PLACEHOLDER.sub(lambda m: text if m.group(1) == name else m.group(0), value)
    if isinstance(value, list):
        return [substitute(v, name, text) for v in value]  # pyright: ignore[reportUnknownVariableType]
    if isinstance(value, dict):
        return {k: substitute(v, name, text) for k, v in value.items()}  # pyright: ignore[reportUnknownVariableType]
    return value


def rule_values(rules: RulesFile) -> list[str]:
    """Every value the rules' ``set`` actions give the target field, in file order, each
    once: the known values a custom entry suggests (TAGS-CHOOSE-4)."""
    out: list[str] = []
    if rules.target is None:
        return out
    for rule in rules.rules:
        for action in rule.actions:
            if not isinstance(action, SetAction) or rules.target not in action.set:
                continue
            value = action.set[rules.target]
            for v in value if isinstance(value, list) else [value]:
                text = str(v).strip()
                if text and text not in out:
                    out.append(text)
    return out


def query_literal(value: str) -> str:
    """A regex that matches exactly ``value``, for a learned rule's query."""
    return "^" + re.escape(value).replace("\\ ", " ") + "$"


def _load_doc(path: Path) -> tuple[YAML, CommentedMap, CommentedSeq]:
    """The file as a round-trip document with its ``rules`` list (created if missing)."""
    yaml = YAML()
    yaml.preserve_quotes = True
    try:
        doc = yaml.load(path.read_text(encoding="utf-8"))
    except (OSError, YAMLError) as exc:
        raise RulesError(f"rules file {path.name}: {exc}") from None
    if doc is None:
        doc = CommentedMap()
    if not isinstance(doc, CommentedMap):
        raise RulesError(f"rules file {path.name} is not a mapping")
    rules = doc.get("rules")
    if rules is None:
        rules = CommentedSeq()
        doc["rules"] = rules
    if not isinstance(rules, CommentedSeq):
        raise RulesError(f"rules file {path.name}: rules is not a list")
    return yaml, doc, rules


def _save_doc(path: Path, yaml: YAML, doc: CommentedMap) -> None:
    out = io.StringIO()
    yaml.dump(doc, out)
    atomic_write(path, out.getvalue().encode("utf-8"))
    _rules.forget(path)
    _discovered.forget(path)


def _find(rules: CommentedSeq, label: str, when: str | None, target: str, value: Any) -> int:
    """Index of the last rule exactly like a learned one, or -1."""
    actions = [{"set": {target: value}}]
    for index in range(len(rules) - 1, -1, -1):
        rule: Any = rules[index]
        if (
            isinstance(rule, dict)
            and rule.get("label") == label
            and rule.get("when") == when
            and rule.get("actions") == actions
        ):
            return index
    return -1


def append_rule(
    path: Path, label: str, when: str | None, target: str, value: FieldValue
) -> str | None:
    """Append a rule to the file, keeping comments and order (TAGS-CHOOSE-10). Returns a
    line saying what was added, or None when the file already has that exact rule (a
    retried decision learns it once)."""
    yaml, doc, rules = _load_doc(path)
    value = list(value) if isinstance(value, list) else value
    if _find(rules, label, when, target, value) >= 0:
        return None
    rule = CommentedMap()
    rule["label"] = label
    if when is not None:
        rule["when"] = when
    setter = CommentedMap()
    setter[target] = value
    action = CommentedMap()
    action["set"] = setter
    rule["actions"] = CommentedSeq([action])
    rules.append(rule)
    _save_doc(path, yaml, doc)
    if when is None:
        return f"{path.name}: added {label!r} to the known values"
    return f"{path.name}: added rule {label!r} for {when!r}"


def learn_rules(
    path: Path, learn: LearnSettings, value: FieldValue
) -> tuple[list[str], list[LearnedRule]]:
    """TAGS-CHOOSE-10: the album's rank_by values no rule matched get a rule setting
    ``value`` on the rules file's target; with none, a value no rule gives yet is added as
    a known value (a rule without a query). Returns what was said and what was added, so
    undo can take the added rules back."""
    if value in (None, "", []):
        return [], []
    if learn.unmatched:
        label = ", ".join(str(v) for v in value) if isinstance(value, list) else str(value)
        # One query term, quoted: backend queries are split at spaces like a shell line.
        when = shlex.quote(
            f"{learn.rank_by}::" + "|".join(query_literal(v) for v in learn.unmatched)
        )
        wanted = [LearnedRule(label=label, when=when, value=value)]
    else:
        known = set(rule_values(load_rules(path)))
        given = [str(v).strip() for v in (value if isinstance(value, list) else [value])]
        wanted = [
            LearnedRule(label=v, value=[v] if isinstance(value, list) else v)
            for v in dict.fromkeys(given)
            if v and v not in known
        ]
    lines: list[str] = []
    added: list[LearnedRule] = []
    for rule in wanted:
        line = append_rule(path, rule.label, rule.when, learn.target, rule.value)
        if line is not None:
            lines.append(line)
            added.append(rule)
    return lines, added


def unlearn_rules(path: Path, target: str, learned: list[LearnedRule]) -> list[str]:
    """Undo: remove each rule a decision learned, if the file still has it unchanged
    (B-234). A rule edited or removed by hand since is left alone."""
    yaml, doc, rules = _load_doc(path)
    lines: list[str] = []
    for rule in learned:
        value = list(rule.value) if isinstance(rule.value, list) else rule.value
        index = _find(rules, rule.label, rule.when, target, value)
        if index >= 0:
            del rules[index]
            lines.append(f"{path.name}: removed learned rule {rule.label!r}")
    if lines:
        _save_doc(path, yaml, doc)
    return lines


def chosen_value(actions: list[dict[str, Any]], target: str, label: str) -> FieldValue:
    """A chosen option's label as the value a learned rule sets on ``target``: a list when
    the option's ``set`` gives a list (B-234)."""
    sets: list[Any] = [a["set"][target] for a in actions if target in (a.get("set") or {})]
    return [label] if sets and isinstance(sets[0], list) else label
