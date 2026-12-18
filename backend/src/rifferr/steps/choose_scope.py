"""Matching tracks on a choice card (F-CHOICE-GROUPS CHOICE-GROUPS-12, F-CHOICE-SCOPE
CHOICE-SCOPE-6): which of the album's tracks ``show_tracks`` matched, and where in each title.
Also which shown fields the suggestion matched (F-REVIEW-POLISH REVIEW-POLISH-6)."""

from __future__ import annotations

import shlex
from collections.abc import Sequence
from typing import TYPE_CHECKING

from rifferr.backends.base import LibraryBackend, QueryError, match_spans
from rifferr.core.choices import MATCHED_TRACKS_MAX, MatchedTrack
from rifferr.core.snapshot import AlbumSnapshot
from rifferr.core.spans import merge
from rifferr.engine.review import track_labels

if TYPE_CHECKING:
    from rifferr.steps.tags_choose import ChoiceOption


class Matched:
    def __init__(self) -> None:
        self.tracks: list[MatchedTrack] = []
        self.more = 0
        self.all = False
        self.facts: list[str] = []


def matched_tracks(
    backend: LibraryBackend, album: AlbumSnapshot, queries: list[tuple[str | None, str]]
) -> Matched:
    """The album's tracks ``queries`` match, by track label (CHOICE-GROUPS-12). A query
    that doesn't parse raises QueryError, failing this album only (CHOICE-GROUPS-13)."""
    out = Matched()
    if not queries:
        return out
    labels = track_labels(album)
    hits: list[MatchedTrack] = []
    for item in album.items:
        found = [(name, query) for name, query in queries if backend.matches(query, item)]
        if not found:
            continue
        names = [f for f, _ in found if f is not None]
        title = item.fields.get("title")
        spans = [s for _, query in found for s in match_spans(backend, query, item, "title")]
        hits.append(
            MatchedTrack(
                item_id=item.id,
                label=labels.get(item.id, item.id),
                title="" if title is None or isinstance(title, list) else str(title),
                facts=names,
                spans=[list(s) for s in merge(spans)],  # CHOICE-SCOPE-6
            )
        )
        out.facts += [f for f in names if f not in out.facts]
    order = [name for name, _ in queries]
    out.facts.sort(key=order.index)
    out.all = bool(hits) and len(hits) == len(album.items)
    out.tracks = hits[:MATCHED_TRACKS_MAX]
    out.more = len(hits) - len(out.tracks)
    return out


def suggest_when(options: Sequence[ChoiceOption], suggested: str | None) -> str | None:
    """The ``suggest.when`` of the suggested option, when it is one of ``options``."""
    return next(
        (o.suggest.when for i, o in enumerate(options) if f"o{i}" == suggested and o.suggest),
        None,
    )


def matched_shown(
    backend: LibraryBackend, query: str | None, album: AlbumSnapshot, show: list[str]
) -> list[str]:
    """The ``show`` fields that a positive, matching term of ``query`` reads, in ``show``
    order. Each OR alternative (words up to one ending in ``,``) is explained on its own,
    so only the alternatives that matched count. ``album`` must carry the facts ``query``
    names. A query that doesn't parse gives nothing: the highlight is only a hint."""
    if query is None:
        return []
    try:
        words = shlex.split(query)
    except ValueError:
        return []
    alternatives: list[list[str]] = [[]]
    for word in words:
        if word.endswith(","):
            alternatives[-1] += [word[:-1]] if word[:-1] else []
            alternatives.append([])
        else:
            alternatives[-1].append(word)
    found: set[str] = set()
    for words_ in alternatives:
        if not words_:
            continue
        try:
            terms = backend.explain_query(shlex.join(words_), album)
        except QueryError:
            continue
        if not terms or not all(t.matched for t in terms):  # this alternative failed
            continue
        for term in terms:
            if term.matched and not term.term.startswith(("^", "-")):  # negated: not a match
                found.update(term.fields)
    return [f for f in show if f in found]
