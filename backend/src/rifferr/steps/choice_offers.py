"""Options a ``tags.choose`` step builds from a rules file (S-TAGS-CHOOSE TAGS-CHOOSE-8,
-9), and the helpers every option uses: matching a query with album facts, running
actions and previewing their changes."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from pydantic import BaseModel

from rifferr.backends.base import LibraryBackend, TemplateError
from rifferr.choice_rules import RulesFile, substitute
from rifferr.core.choices import ChoiceOffer, ChoicePreview
from rifferr.core.facts import referenced
from rifferr.core.snapshot import AlbumSnapshot, FieldValue
from rifferr.engine import StepFailure
from rifferr.tagscript.evaluator import ScriptResult, run_script
from rifferr.tagscript.models import TagScript


def with_facts(
    backend: LibraryBackend,
    album: AlbumSnapshot,
    text: str,
    extra_known: frozenset[str] = frozenset(),
) -> AlbumSnapshot:
    """``album`` with its computed facts when ``text`` names one (ALBUM-FACTS-3)."""
    if "rf_" not in text:
        return album
    facts = backend.album_facts(album, only=referenced(text))
    if extra_known:
        aa = text_value(album.fields.get("albumartist"))
        if aa is not None and aa.strip().casefold() in extra_known:
            facts = {**facts, "rf_known_albumartist": 1}
    return album.model_copy(update={"fields": {**album.fields, **facts}})


def matches(
    backend: LibraryBackend,
    query: str,
    album: AlbumSnapshot,
    extra_known: frozenset[str] = frozenset(),
) -> bool:
    return backend.matches(query, with_facts(backend, album, query, extra_known))


def run_actions(actions: list[Any], album: AlbumSnapshot, backend: LibraryBackend) -> ScriptResult:
    script = TagScript.model_validate({"idempotence": "off", "actions": actions})
    return run_script(script, album, backend)


def preview(result: ScriptResult) -> list[ChoicePreview]:
    return [
        ChoicePreview(
            target=d.target, field=d.field, before=d.before, after=d.after, deleted=d.deleted
        )
        for d in result.diffs()
    ]


def dump(actions: list[Any]) -> list[dict[str, Any]]:
    return [
        a.model_dump(mode="json", by_alias=True, exclude_none=True)
        if isinstance(a, BaseModel)
        else dict(a)
        for a in actions
    ]


def rank_values(album: AlbumSnapshot, field: str) -> list[str]:
    value = album.fields.get(field)
    if isinstance(value, list):
        return [v for v in value if v]
    if value is None or value == "":
        return []
    return [str(value)]


def rule_offers(
    rules: RulesFile,
    album: AlbumSnapshot,
    backend: LibraryBackend,
    rank_by: str | None,
    taken: set[str],
    keep: Callable[[str], bool] | None = None,
    extra_known: frozenset[str] = frozenset(),
) -> tuple[list[ChoiceOffer], list[str]]:
    """Rules that match the album, ranked by how many ``rank_by`` values each matches
    (ties keep file order), then fallback options for values no rule matched
    (TAGS-CHOOSE-8, -9; with ``only_labels``, only those naming a rule's label). Also
    returns those unmatched values. A rule that would change nothing is offered, marked
    current, only when ``keep(label)`` (CHOICE-MEMORY-1)."""
    values = rank_values(album, rank_by) if rank_by is not None else []
    matched: set[str] = set()
    ranked: list[tuple[int, int, ChoiceOffer]] = []
    seen: dict[str, set[str]] = {}  # offered rule label: the values its rules matched
    for index, rule in enumerate(rules.rules):
        if rule.when is None:  # a known value only (TAGS-CHOOSE-8)
            continue
        when = rule.when
        hits = (
            [v for v in values if matches(backend, when, _with(album, rank_by, v), extra_known)]
            if rank_by is not None
            else []
        )
        matched.update(hits)
        count = (
            len(hits) if rank_by is not None else int(matches(backend, when, album, extra_known))
        )
        if count == 0 or rule.label in taken:
            continue
        if rule.label in seen:  # B-234: a learned rule repeats a label; one option counts both
            seen[rule.label].update(hits)
            continue
        result = run_actions(list(rule.actions), album, backend)
        unchanged = not result.diffs()
        if result.error is not None or (unchanged and not (keep and keep(rule.label))):
            continue
        offer = ChoiceOffer(
            key=f"r{index}",
            label=rule.label,
            actions=dump(list(rule.actions)),
            preview=preview(result),
            rule=True,
            description=rule.description,
            matched=count,
            current=unchanged,
        )
        seen[rule.label] = set(hits)
        ranked.append((count, len(ranked), offer))
    for n, (count, order, offer) in enumerate(ranked):
        if len(seen[offer.label]) > count:
            count = len(seen[offer.label])
            ranked[n] = (count, order, offer.model_copy(update={"matched": count}))
    unmatched = [v for v in values if v not in matched]
    if rules.fallback is not None and unmatched:
        by_label: dict[str, int] = {}
        for value in unmatched:
            template = substitute(rules.fallback.template, "value", backend.escape_template(value))
            try:
                choice = backend.evaluate(template, album).strip()
            except TemplateError:
                choice = value
            if choice:
                by_label[choice] = by_label.get(choice, 0) + 1
        existing = taken | {o.label for _, _, o in ranked}
        labels = {r.label for r in rules.rules} if rules.fallback.only_labels else None
        for index, (choice, count) in enumerate(by_label.items()):
            if choice in existing or (labels is not None and choice not in labels):  # B-234
                continue
            actions = substitute(rules.fallback.actions, "choice", backend.escape_template(choice))
            try:
                result = run_actions(actions, album, backend)
            except ValueError as exc:
                raise StepFailure(f"rules file fallback actions: {exc}") from None
            unchanged = not result.diffs()
            if result.error is not None or (unchanged and not (keep and keep(choice))):
                continue
            offer = ChoiceOffer(
                key=f"f{index}",
                label=choice,
                actions=dump(actions),
                preview=preview(result),
                rule=True,
                matched=count,
                current=unchanged,
            )
            ranked.append((count, len(ranked), offer))
    ranked.sort(key=lambda r: (-r[0], r[1]))
    return [o for _, _, o in ranked], unmatched


def _with(album: AlbumSnapshot, field: str, value: str) -> AlbumSnapshot:
    return album.model_copy(update={"fields": {**album.fields, field: [value]}})


def text_value(value: FieldValue) -> str | None:
    if value is None or value == "" or isinstance(value, list):
        return None
    return str(value)
