"""Matching tracks on a choice card (F-CHOICE-GROUPS CHOICE-GROUPS-12, F-CHOICE-SCOPE
CHOICE-SCOPE-6): which of the album's tracks ``show_tracks`` matched, and where in each title."""

from __future__ import annotations

from rifferr.backends.base import LibraryBackend, match_spans
from rifferr.core.choices import MATCHED_TRACKS_MAX, MatchedTrack
from rifferr.core.snapshot import AlbumSnapshot
from rifferr.core.spans import merge
from rifferr.engine.review import track_labels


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
