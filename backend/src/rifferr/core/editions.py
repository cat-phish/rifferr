"""Edition compare (F-EDITION-COMPARE): tell duplicate copies apart by rules.

Pure: the worker gathers one ``EditionFacts`` per copy (EDITION-COMPARE-4) and
``compare`` turns them into an ``EditionVerdict``. Which signals count, their labels and
the suffix format come from the profile's rules file (non-negotiable 1); only the
condition kinds below are built in (EDITION-COMPARE-2).
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from collections.abc import Mapping, Sequence
from difflib import SequenceMatcher
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from rifferr.core.changeset import ChangeSetAI
from rifferr.core.snapshot import FieldValue

#: Log files read per copy, and bytes read per file (EDITION-COMPARE-4).
MAX_LOG_FILES = 20
MAX_LOG_BYTES = 64 * 1024
#: Log text per file sent to the AI (EDITION-COMPARE-8).
AI_LOG_CHARS = 4 * 1024

NEW = "new"
NO_SIGNAL = "no signal tells the copies apart"
FOLDER_NOT_FOUND = "folder not found"

_FROZEN = ConfigDict(frozen=True, extra="forbid")
# ``copy`` would shadow BaseModel.copy, so the attribute is ``copy_id``; JSON says "copy".
_COPY = ConfigDict(frozen=True, extra="forbid", validate_by_name=True, serialize_by_alias=True)
_REGEX_KINDS = ("folder", "files", "log")
_FIELD_KINDS = ("higher", "differs", "fact")
_KINDS = (*_REGEX_KINDS, *_FIELD_KINDS, "field", "more_tracks", "any", "all")


class EditionRulesError(Exception):
    """The rules file can't be used (EDITION-COMPARE-2)."""


def _check(cond: Any, where: str) -> None:
    """Raise ValueError when ``cond`` isn't a valid condition."""
    if not isinstance(cond, Mapping) or len(cond) != 1:  # pyright: ignore[reportUnknownArgumentType]
        raise ValueError(f"{where}: a condition is one of {', '.join(_KINDS)}")
    ((kind, arg),) = cond.items()  # pyright: ignore[reportUnknownVariableType]
    if kind not in _KINDS:
        raise ValueError(f"{where}: unknown condition kind {kind!r}")
    if kind in ("any", "all"):
        if not isinstance(arg, list) or not arg:
            raise ValueError(f"{where}: {kind} needs a list of conditions")
        for n, sub in enumerate(arg):  # pyright: ignore[reportUnknownVariableType, reportUnknownArgumentType]
            _check(sub, f"{where}.{kind}[{n}]")
    elif kind in _REGEX_KINDS:
        _regex(arg, f"{where}.{kind}")
    elif kind == "field":
        if not isinstance(arg, Mapping) or not arg:
            raise ValueError(f"{where}: field needs {{<name>: <regex>}}")
        for name, rx in arg.items():  # pyright: ignore[reportUnknownVariableType]
            _regex(rx, f"{where}.field.{name}")
    elif kind == "more_tracks":
        if not isinstance(arg, int) or isinstance(arg, bool) or arg < 1:
            raise ValueError(f"{where}: more_tracks needs a whole number of 1 or more")
    elif not isinstance(arg, str) or not arg:
        raise ValueError(
            f"{where}: {kind} needs a {'folder fact' if kind == 'fact' else 'field'} name"
        )


def _regex(value: Any, where: str) -> None:
    if not isinstance(value, str):
        raise ValueError(f"{where}: needs a regex string")
    try:
        re.compile(value)
    except re.error as exc:
        raise ValueError(f"{where}: not a valid regex: {exc}") from None


class EditionSignal(BaseModel):
    model_config = _FROZEN

    name: str = Field(min_length=1)
    label: str = Field(min_length=1)
    priority: int = 0
    when: dict[str, Any]

    @field_validator("when")
    @classmethod
    def _when(cls, value: dict[str, Any]) -> dict[str, Any]:
        _check(value, "when")
        return value


class LooseMatch(BaseModel):
    """``loose:`` in the rules file: how titles are compared to group copies whose
    titles differ (S-LIBRARY-EDITIONS LIBRARY-EDITIONS-7)."""

    model_config = _FROZEN

    ignore: list[str] = Field(
        default_factory=list[str], description="Regexes removed from titles before comparing"
    )
    min_tokens: int = Field(default=2, ge=1)
    ratio: float | None = Field(default=None, gt=0, le=1)

    @field_validator("ignore")
    @classmethod
    def _regexes(cls, value: list[str]) -> list[str]:
        for n, rx in enumerate(value):
            _regex(rx, f"ignore[{n}]")
        return value


class EditionRules(BaseModel):
    """``editions.rules`` (EDITION-COMPARE-2)."""

    model_config = _FROZEN

    suffix: str = " ({label})"
    logs: list[str] = Field(default_factory=lambda: ["*.log", "*.txt", "*.nfo"])
    guidance: str | None = None
    loose: LooseMatch = Field(default_factory=LooseMatch)
    signals: list[EditionSignal] = Field(default_factory=list[EditionSignal])

    @classmethod
    def from_mapping(cls, data: Any, source: str) -> EditionRules:
        """Validate parsed YAML; errors name ``source`` and the signal."""
        if not isinstance(data, Mapping):
            raise EditionRulesError(f"{source}: must be a mapping with signals")
        raw: Any = data.get("signals") or []  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
        if not isinstance(raw, list):
            raise EditionRulesError(f"{source}: signals must be a list")
        seen: set[str] = set()
        for n, sig in enumerate(raw):  # pyright: ignore[reportUnknownVariableType, reportUnknownArgumentType]
            name: Any = sig.get("name") if isinstance(sig, Mapping) else None  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
            where = f"{source}: signal {name or n + 1}"
            if name in seen:
                raise EditionRulesError(f"{where}: the name is used twice")
            seen.add(str(name))  # pyright: ignore[reportUnknownArgumentType]
            try:
                EditionSignal.model_validate(sig)
            except ValidationError as exc:
                raise EditionRulesError(f"{where}: {_problems(exc)}") from None
        try:
            return cls.model_validate(data)
        except ValidationError as exc:
            raise EditionRulesError(f"{source}: {_problems(exc)}") from None


def fact_names(rules: EditionRules) -> set[str]:
    """The folder facts the rules' ``fact:`` conditions name (EDITION-COMPARE-2a)."""
    found: set[str] = set()

    def walk(cond: Mapping[str, Any]) -> None:
        ((kind, arg),) = cond.items()
        if kind == "fact":
            found.add(arg)
        elif kind in ("any", "all"):
            for sub in arg:
                walk(sub)

    for sig in rules.signals:
        walk(sig.when)
    return found


def _problems(exc: ValidationError) -> str:
    return "; ".join(
        f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" if e["loc"] else e["msg"]
        for e in exc.errors()
    )


class EditionFacts(BaseModel):
    """One copy, gathered read-only by the worker (EDITION-COMPARE-4)."""

    model_config = _COPY

    copy_id: str = Field(alias="copy")
    label: str
    folder: str | None = None
    fields: dict[str, FieldValue] = Field(default_factory=dict[str, FieldValue])
    items: list[dict[str, FieldValue]] = Field(default_factory=list[dict[str, FieldValue]])
    files: list[str] = Field(default_factory=list[str])
    logs: dict[str, str] = Field(default_factory=dict[str, str])
    facts: dict[str, int] = Field(
        default_factory=dict[str, int], description="Folder fact counts (C-FOLDER-FACTS)"
    )
    notes: list[str] = Field(default_factory=list[str])


class SignalHit(BaseModel):
    model_config = _FROZEN

    signal: str
    label: str
    priority: int
    evidence: str


class CopyVerdict(BaseModel):
    model_config = _COPY

    copy_id: str = Field(alias="copy")
    distinguishing: list[SignalHit] = Field(default_factory=list[SignalHit])
    shared: list[SignalHit] = Field(default_factory=list[SignalHit])
    label: str | None = None
    suffix: str | None = None
    notes: list[str] = Field(default_factory=list[str])


class EditionAI(BaseModel):
    model_config = _COPY

    copy_id: str = Field(alias="copy")
    label: str | None
    suffix: str | None
    confidence: float = Field(ge=0, le=1)
    reason: str = Field(max_length=300)


class EditionVerdict(BaseModel):
    model_config = _COPY

    copies: list[CopyVerdict] = Field(default_factory=list[CopyVerdict])
    sure: bool = False
    reason: str | None = None
    ai: list[EditionAI] | None = None
    ai_error: str | None = None
    ai_request: ChangeSetAI | None = Field(
        default=None, description="What the AI was sent, for the renames it suggests (AI-CORE-18)"
    )
    error: str | None = None
    ai_available: bool = Field(
        default=False, description="An AI provider is set up, so Ask AI works (EDITION-COMPARE-9)"
    )


# --- evaluation --------------------------------------------------------------------------


def _text(value: FieldValue) -> str:
    if isinstance(value, list):
        return "; ".join(value)
    return "" if value is None else str(value)


def _hashable(value: FieldValue) -> Any:
    return tuple(value) if isinstance(value, list) else value


def field_value(facts: EditionFacts, name: str) -> FieldValue:
    """An album field, or for an item field its most common value (EDITION-COMPARE-2)."""
    if name in facts.fields:
        return facts.fields[name]
    values = [i[name] for i in facts.items if i.get(name) not in (None, "")]
    if not values:
        return None
    key, _ = Counter(_hashable(v) for v in values).most_common(1)[0]
    return next(v for v in values if _hashable(v) == key)


def _number(facts: EditionFacts, name: str) -> float | None:
    """The album field, or the largest item value, as a number."""
    raw = [facts.fields.get(name)] if name in facts.fields else [i.get(name) for i in facts.items]
    nums = [float(v) for v in raw if isinstance(v, int | float) and not isinstance(v, bool)]
    return max(nums) if nums else None


def _fmt(n: float) -> str:
    return str(int(n)) if n == int(n) else str(n)


def _fires(cond: Mapping[str, Any], me: EditionFacts, others: Sequence[EditionFacts]) -> str | None:
    """Evidence when ``cond`` holds for ``me``, else None."""
    ((kind, arg),) = cond.items()
    if kind == "any":
        return next((e for c in arg if (e := _fires(c, me, others)) is not None), None)
    if kind == "all":
        each = [_fires(c, me, others) for c in arg]
        return None if None in each else "; ".join(e for e in each if e)
    if kind == "folder":
        m = re.search(arg, me.folder) if me.folder else None
        return f'folder: "{m.group(0)}"' if m else None
    if kind == "files":
        return next((f"file: {f}" for f in me.files if re.search(arg, f)), None)
    if kind == "log":
        for name, text in me.logs.items():
            if m := re.search(arg, text):
                return f'{name}: "{m.group(0)}"'
        return None
    if kind == "fact":
        n = me.facts.get(arg, 0)
        return f"{arg}: {n}" if n >= 1 else None
    if kind == "field":
        found: list[str] = []
        for name, rx in arg.items():
            value = _text(field_value(me, name))
            if not value or not re.search(rx, value):
                return None
            found.append(f"{name}: {value}")
        return "; ".join(found)
    if not others:
        return None  # the relative kinds compare copies
    if kind == "more_tracks":
        if all(len(me.items) >= len(o.items) + arg for o in others):
            rest = ", ".join(str(len(o.items)) for o in others)
            return f"{len(me.items)} tracks (others: {rest})"
        return None
    if kind == "higher":
        mine = _number(me, arg)
        theirs = [_number(o, arg) for o in others]
        if mine is not None and all(t is None or mine > t for t in theirs):
            rest = ", ".join("-" if t is None else _fmt(t) for t in theirs)
            return f"{arg}: {_fmt(mine)} (others: {rest})"
        return None
    # differs
    value = field_value(me, arg)
    if value in (None, "") or any(field_value(o, arg) == value for o in others):
        return None
    return f"{arg}: {_text(value)}"


def _title(facts: EditionFacts) -> str:
    return _text(facts.fields.get("album"))


def compare(copies: Sequence[EditionFacts], rules: EditionRules) -> EditionVerdict:
    """The rules verdict over ``copies``; the first is the subject (EDITION-COMPARE-1, -3, -5)."""
    hits: list[list[SignalHit | None]] = []
    for n, me in enumerate(copies):
        others = [c for k, c in enumerate(copies) if k != n]
        row: list[SignalHit | None] = []
        for sig in rules.signals:
            ev = _fires(sig.when, me, others)
            row.append(
                None
                if ev is None
                else SignalHit(signal=sig.name, label=sig.label, priority=sig.priority, evidence=ev)
            )
        hits.append(row)

    verdicts: list[CopyVerdict] = []
    titles: list[str] = []
    ties: list[str] = []
    for n, me in enumerate(copies):
        mine: list[tuple[int, SignalHit]] = []
        shared: list[SignalHit] = []
        for s, hit in enumerate(hits[n]):
            if hit is None:
                continue
            firing = sum(1 for row in hits if row[s] is not None)
            if firing == len(copies) and len(copies) > 1:
                shared.append(hit)
            elif firing == 1:
                mine.append((s, hit))
        mine.sort(key=lambda p: (-p[1].priority, p[0]))
        ordered = [h for _, h in mine]
        label = ordered[0].label if ordered else None
        title = _title(me)
        suffix = rules.suffix.replace("{label}", label) if label else None
        if suffix and title.endswith(suffix):
            suffix = None  # already there: never add it twice
        if len(ordered) > 1 and ordered[0].priority == ordered[1].priority:
            ties.append(
                f"{me.label}: {ordered[0].label} and {ordered[1].label} tie at priority "
                f"{ordered[0].priority}"
            )
        titles.append(title + (suffix or ""))
        verdicts.append(
            CopyVerdict(
                copy=me.copy_id,
                distinguishing=ordered,
                shared=shared,
                label=label,
                suffix=suffix,
                notes=list(me.notes),
            )
        )

    reason: str | None = None
    folded = [t.casefold() for t in titles]
    same = [
        (a, b)
        for a in range(len(copies))
        for b in range(a + 1, len(copies))
        if folded[a] == folded[b]
    ]
    if not any(v.distinguishing for v in verdicts):
        reason = NO_SIGNAL
    elif same:
        a, b = same[0]
        reason = f"{copies[a].label} and {copies[b].label} would keep the same title"
    elif ties:
        reason = ties[0]
    return EditionVerdict(copies=verdicts, sure=reason is None, reason=reason)


# --- AI (EDITION-COMPARE-8) --------------------------------------------------------------

EDITION_TASK = "edition.compare"
#: Album fields the AI sees, when set.
AI_FIELDS = (
    "albumartist",
    "album",
    "year",
    "original_year",
    "label",
    "catalognum",
    "media",
    "country",
    "albumdisambig",
    "albumtype",
    "albumstatus",
)
#: File names sent per copy.
AI_FILES = 50


class EditionAICopy(BaseModel):
    model_config = _COPY

    copy_id: str = Field(alias="copy")
    label: str
    folder: str | None = None
    fields: dict[str, FieldValue] = Field(default_factory=dict[str, FieldValue])
    tracks: int = 0
    formats: list[str] = Field(default_factory=list[str])
    files: list[str] = Field(default_factory=list[str])
    logs: dict[str, str] = Field(default_factory=dict[str, str])
    signals: list[str] = Field(default_factory=list[str], description="What the rules found")


class EditionCompareInput(BaseModel):
    model_config = _FROZEN

    copies: list[EditionAICopy]
    labels: list[str]
    suffix: str = " ({label})"
    guidance: str | None = None


def ai_input(
    copies: Sequence[EditionFacts], rules: EditionRules, verdict: EditionVerdict
) -> EditionCompareInput:
    """What the AI is sent: the copies' facts with log text cut to AI_LOG_CHARS per file."""
    hits = {v.copy_id: v for v in verdict.copies}
    out: list[EditionAICopy] = []
    for c in copies:
        v = hits.get(c.copy_id)
        found = [*(v.distinguishing if v else []), *(v.shared if v else [])]
        out.append(
            EditionAICopy(
                copy=c.copy_id,
                label=c.label,
                folder=c.folder,
                fields={k: c.fields[k] for k in AI_FIELDS if c.fields.get(k) not in (None, "")},
                tracks=len(c.items),
                formats=sorted({str(i["format"]) for i in c.items if i.get("format")}),
                files=c.files[:AI_FILES],
                logs={n: t[:AI_LOG_CHARS] for n, t in c.logs.items()},
                signals=[f"{h.label} ({h.evidence})" for h in found],
            )
        )
    labels = list(dict.fromkeys(s.label for s in rules.signals))
    return EditionCompareInput(
        copies=out, labels=labels, suffix=rules.suffix, guidance=rules.guidance
    )


def with_ai(verdict: EditionVerdict, ai: list[EditionAI], request: ChangeSetAI) -> EditionVerdict:
    """The verdict with an AI answer next to the rules' (EDITION-COMPARE-7)."""
    return verdict.model_copy(update={"ai": ai, "ai_error": None, "ai_request": request})


# --- loose groups (S-LIBRARY-EDITIONS LIBRARY-EDITIONS-7) --------------------------------


def normalize_title(title: str, loose: LooseMatch) -> str:
    """Case-folded (NFKC), ``ignore`` matches removed, apostrophes dropped, every other
    character that isn't a letter or digit a space."""
    text = unicodedata.normalize("NFKC", title).casefold()
    for rx in loose.ignore:
        text = re.sub(rx, "", text, flags=re.IGNORECASE)
    text = re.sub(r"['\u2019\u02bc`]", "", text)
    return " ".join("".join(ch if ch.isalnum() else " " for ch in text).split())


class LooseAlbum(BaseModel):
    """What loose matching sees of one album."""

    model_config = _FROZEN

    id: str
    albumartist: str
    album: str
    mb_releasegroupid: str = ""


def _same(a: str, b: str, ta: set[str], tb: set[str], loose: LooseMatch) -> bool:
    if a == b:
        return True
    small, big = (ta, tb) if len(ta) <= len(tb) else (tb, ta)
    if len(small) >= loose.min_tokens and small <= big:
        return True
    return loose.ratio is not None and SequenceMatcher(None, a, b).ratio() >= loose.ratio


def loose_groups(albums: Sequence[LooseAlbum], loose: LooseMatch) -> list[list[str]]:
    """Connected groups of two or more albums by the same album artist (case-folded) whose
    titles match loosely or that share a release group; each group's ids in input order,
    groups in order of their first album."""
    parent = list(range(len(albums)))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    by_artist: dict[str, list[int]] = {}
    for n, a in enumerate(albums):
        if a.albumartist.strip() and a.album.strip():
            by_artist.setdefault(a.albumartist.strip().casefold(), []).append(n)
    for members in by_artist.values():
        titles = {n: normalize_title(albums[n].album, loose) for n in members}
        tokens = {n: set(titles[n].split()) for n in members}
        for x, i in enumerate(members):
            for j in members[x + 1 :]:
                rg_i, rg_j = albums[i].mb_releasegroupid, albums[j].mb_releasegroupid
                if (rg_i and rg_i == rg_j) or _same(
                    titles[i], titles[j], tokens[i], tokens[j], loose
                ):
                    parent[find(j)] = find(i)
    groups: dict[int, list[str]] = {}
    for n, a in enumerate(albums):
        if a.albumartist.strip() and a.album.strip():
            groups.setdefault(find(n), []).append(a.id)
    return [g for g in groups.values() if len(g) > 1]
