"""The album's search name (F-SEARCH-LINKS SEARCH-LINKS-11 to -13).

Workflows often add fixed text to an album name, such as ``set: {album: "$album (Vinyl)"}``.
Searching a cover site or Discogs for "Abbey Road (Vinyl)" finds less than "Abbey Road",
so search links and cover queries use the album name with that text removed.

Pure: callers pass the actions they read from workflow and script files. Reading those
files lives in ``rifferr.search_names``.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from typing import Annotated, Any, Final, cast

import regex
from pydantic import AfterValidator, BaseModel, ConfigDict, Field

from rifferr.core.workflow.interpolation import InterpolationError, substitute

STRIP_TIMEOUT: Final = 0.5
"""Seconds one strip pattern may spend on one album name, as script regexes (SEC-124)."""

# ``$album`` or ``${album}``, not ``$albumartist``.
_ALBUM_REF: Final = re.compile(r"\$(?:album(?![A-Za-z0-9_])|\{album\})")
# Anything else beets reads as template syntax: another field, a function or an escape.
_TEMPLATE_SYNTAX: Final = re.compile(r"[$%]")


def _valid_regex(value: str) -> str:
    try:
        regex.compile(value)
    except regex.error as exc:
        raise ValueError(f"invalid regex: {exc}") from None
    return value


StripRegex = Annotated[str, AfterValidator(_valid_regex)]


class SearchSettings(BaseModel):
    """``search`` in ``profile.yaml`` (SEARCH-LINKS-13)."""

    model_config = ConfigDict(extra="forbid")

    album_strip: list[StripRegex] = Field(
        default_factory=list[str],
        description="Regexes whose matches are removed from album names in searches, before "
        "the patterns derived from workflow actions",
    )


class DerivedPattern(BaseModel):
    """What one action that sets ``album`` contributes (SEARCH-LINKS-12, -15)."""

    model_config = ConfigDict(frozen=True)

    source: str = Field(description='Where the action is, e.g. "workflows/main.yaml: step x"')
    template: str = Field(description="The album template, with {{ vars }} filled in")
    pattern: str | None = Field(default=None, description="The regex it adds; null: not derived")
    reason: str | None = Field(default=None, description="Why it is not derived")


def album_pattern(template: str) -> tuple[str | None, str | None]:
    """``(pattern, reason)`` for an ``album`` template. ``(None, None)``: the template
    contributes nothing (``$album`` alone, or no ``$album`` at all)."""
    refs = list(_ALBUM_REF.finditer(template))
    if not refs:
        return None, None
    if len(refs) > 1:
        return None, "uses $album more than once"
    prefix, suffix = template[: refs[0].start()], template[refs[0].end() :]
    if _TEMPLATE_SYNTAX.search(prefix + suffix):
        return None, "has another field or template function around $album"
    parts = ([f"^{re.escape(prefix)}"] if prefix else []) + (
        [f"{re.escape(suffix)}$"] if suffix else []
    )
    return ("|".join(parts) or None), None


def _vars_lookup(values: Mapping[str, str]) -> Any:
    def lookup(path: tuple[str, ...]) -> str:
        if len(path) == 2 and path[0] == "vars" and path[1] in values:
            return values[path[1]]
        raise InterpolationError("{{ " + ".".join(path) + " }} is not a profile variable")

    return lookup


def action_patterns(
    actions: object, source: str, variables: Mapping[str, str]
) -> list[DerivedPattern]:
    """The patterns of the ``set: {album: ...}`` actions in a raw action list, in order."""
    out: list[DerivedPattern] = []
    if not isinstance(actions, list):
        return out
    for index, action in enumerate(cast(list[Any], actions)):
        if not isinstance(action, Mapping):
            continue
        fields = cast(Mapping[str, Any], action).get("set")
        value = (
            cast(Mapping[str, Any], fields).get("album") if isinstance(fields, Mapping) else None
        )
        if not isinstance(value, str):
            continue
        where = f"{source}, action {index + 1}"
        try:
            template = substitute(value, _vars_lookup(variables))
        except InterpolationError as exc:
            out.append(DerivedPattern(source=where, template=value, reason=str(exc)))
            continue
        pattern, reason = album_pattern(template)
        if pattern or reason:
            out.append(
                DerivedPattern(source=where, template=template, pattern=pattern, reason=reason)
            )
    return out


def strip_patterns(manual: Sequence[str], derived: Iterable[DerivedPattern]) -> list[str]:
    """Manual regexes first, then derived ones; a repeated pattern counts once."""
    return list(dict.fromkeys([*manual, *(d.pattern for d in derived if d.pattern)]))


def search_name(name: str, patterns: Sequence[str]) -> str:
    """``name`` with every pattern's matches removed, repeated until nothing changes. A name
    that would end up empty comes back unchanged (SEARCH-LINKS-11, -13)."""
    out = name
    changed = True
    while changed:
        changed = False
        for pattern in patterns:
            try:
                new = regex.sub(pattern, "", out, timeout=STRIP_TIMEOUT)
            except (regex.error, TimeoutError):
                continue  # profile loading rejects bad regexes; a slow one is skipped
            if new != out:
                out, changed = new, True
    return out if out.strip() else name
