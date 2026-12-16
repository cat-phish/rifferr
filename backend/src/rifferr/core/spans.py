"""Match spans: the parts of a field's text a query term matched (F-CHOICE-SCOPE
CHOICE-SCOPE-6). Pure helpers shared by the backends' ``match_spans``."""

from __future__ import annotations

import re
from collections.abc import Iterable

Span = tuple[int, int]
"""``[start, end)`` character offsets into the field's text."""


def regex_spans(pattern: re.Pattern[str] | str, text: str) -> list[Span]:
    """Every non-empty match of ``pattern`` in ``text``."""
    return [m.span() for m in re.finditer(pattern, text) if m.end() > m.start()]


def substring_spans(needle: str, text: str) -> list[Span]:
    """Every occurrence of ``needle`` in ``text``, ignoring case.

    shortcut: IGNORECASE instead of beets' ``lower()`` so offsets stay true for letters
    whose lower case has another length; they differ only for such rare letters."""
    if not needle:
        return []
    return regex_spans(re.compile(re.escape(needle), re.IGNORECASE), text)


def merge(spans: Iterable[Span]) -> list[Span]:
    """Sorted, with overlapping and touching ranges joined."""
    out: list[Span] = []
    for start, end in sorted(spans):
        if out and start <= out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], end))
        else:
            out.append((start, end))
    return out
