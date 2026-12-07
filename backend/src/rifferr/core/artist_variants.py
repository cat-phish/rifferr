"""Variant spellings of an artist (F-ARTIST-VARIANTS): the spelling key, the rules that
build it, an index of known values, and the remembered decisions. Pure: backends read the
library and the files and hand the rows in."""

from __future__ import annotations

import bisect
import difflib
import re
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from rifferr.core.ai_validate import Lookalikes, match_key

MatchedBy = Literal["key", "mbid", "sort", "fuzzy"]
_SPACE = re.compile(r"\s+")
#: Fixpoint passes of the key (ARTIST-VARIANTS-3); rules that need more are rejected.
_PASSES = 8
#: Blocking band for fuzzy candidates: key length within this share (ARTIST-VARIANTS-6).
_LENGTH_BAND = 0.2


class FuzzyRules(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    threshold: float = Field(ge=0.5, le=1.0)
    min_length: int = Field(default=6, ge=1)


class VariantRules(BaseModel):
    """The ``rifferr.artist_variants`` rules file (ARTIST-VARIANTS-1, -2). Nothing is
    built in except ``match_key``'s case and Unicode normalization."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    fields: list[str] = Field(default_factory=lambda: ["albumartist"], min_length=1)
    fold_accents: bool = False
    equivalent: list[list[str]] = Field(default_factory=list[list[str]])
    strip: list[str] = Field(default_factory=list[str])
    ignore_leading: list[str] = Field(default_factory=list[str])
    ignore: list[str] = Field(
        default_factory=list[str],
        description="Values that are never artist names (e.g. Collaboration, Various Artists)",
    )
    lookalikes: Lookalikes = Field(default_factory=Lookalikes)
    fuzzy: FuzzyRules | None = None
    memory: str | None = Field(
        default=None, description="Memory file, relative to this rules file's folder"
    )

    @field_validator("equivalent")
    @classmethod
    def _groups(cls, groups: list[list[str]]) -> list[list[str]]:
        for g in groups:
            if len(g) < 2 or any(not t.strip() for t in g):
                raise ValueError(f"equivalent group {g!r}: give at least two non-blank texts")
        return groups

    @model_validator(mode="after")
    def _idempotent(self) -> Self:
        """ARTIST-VARIANTS-3: a canonical entry must not itself be rewritten."""
        table = self._table()
        for group in self.equivalent:
            canon = _fold(group[0])
            hit = table.pattern.search(canon) if table.pattern else None
            if hit is not None and table.replace[hit.group(0)] != hit.group(0):
                other = next(t for g in self.equivalent for t in g[1:] if _fold(t) == hit.group(0))
                raise ValueError(
                    f"equivalent: {group[0]!r} contains {other!r} of another group, so the "
                    "result would depend on the order"
                )
        return self

    def _table(self) -> _Table:
        replace: dict[str, str] = {}
        for group in self.equivalent:
            canon = _fold(group[0])
            for text in group[1:]:
                replace.setdefault(_fold(text), canon)
        if not replace:
            return _Table(None, {})
        parts: list[str] = []
        for text in sorted(replace, key=len, reverse=True):
            before = r"(?<!\w)" if text[0].isalnum() else ""
            after = r"(?!\w)" if text[-1].isalnum() else ""
            parts.append(before + re.escape(text) + after)
        return _Table(re.compile("|".join(parts)), replace)

    def key(self, value: str) -> str:
        """The spelling key (ARTIST-VARIANTS-2), run to a fixpoint so it is idempotent."""
        return _Keyer.of(self)(value)

    def is_ignored(self, value: str) -> bool:
        """Whether ``value`` is one of ``ignore`` (ARTIST-VARIANTS-4a)."""
        return _Keyer.of(self).is_ignored(value)


@dataclass(frozen=True)
class _Table:
    pattern: re.Pattern[str] | None
    replace: dict[str, str]


def _fold(text: str) -> str:
    return unicodedata.normalize("NFKC", text.casefold())


class _Keyer:
    _cache: dict[int, tuple[VariantRules, _Keyer]] = {}  # noqa: RUF012

    def __init__(self, rules: VariantRules) -> None:
        self.rules = rules
        self.table = rules._table()  # pyright: ignore[reportPrivateUsage]
        self.strip = {ord(c): None for s in rules.strip for c in _fold(s)}
        self.leading = [_fold(t) for t in rules.ignore_leading if t.strip()]
        self.ignored = frozenset(_fold(t).strip() for t in rules.ignore if t.strip())

    def is_ignored(self, value: str) -> bool:
        return bool(self.ignored) and _fold(value).strip() in self.ignored

    @classmethod
    def of(cls, rules: VariantRules) -> _Keyer:
        found = cls._cache.get(id(rules))
        if found is None or found[0] is not rules:
            found = (rules, cls(rules))
            cls._cache[id(rules)] = found
        return found[1]

    def once(self, text: str) -> str:
        if self.rules.fold_accents:
            text = unicodedata.normalize("NFKD", text)
            text = unicodedata.normalize(
                "NFKC", "".join(c for c in text if not unicodedata.combining(c))
            )
        if self.table.pattern is not None:
            table = self.table.replace
            text = self.table.pattern.sub(lambda m: table[m.group(0)], text)
        text = _SPACE.sub(" ", text.translate(self.strip)).strip()
        for lead in self.leading:
            if text.startswith(lead) and len(text) > len(lead.strip()):
                text = text[len(lead) :].strip()
        return text

    def __call__(self, value: str) -> str:
        text = match_key(value, self.rules.lookalikes)
        for _ in range(_PASSES):
            nxt = self.once(text)
            if nxt == text:
                return text
            text = nxt
        return text


# -- index ----------------------------------------------------------------------------


@dataclass(frozen=True)
class ArtistRow:
    """One value of a configured field on one album, as a backend reads it."""

    value: str
    album_id: str
    mbid: str | None = None
    sort: str | None = None
    multi_credit: bool = False


class ArtistVariant(BaseModel):
    """Another spelling of a value, and how it matched (ARTIST-VARIANTS-6)."""

    model_config = ConfigDict(frozen=True)

    value: str
    albums: int = Field(description="Albums holding it, the album under review not counted")
    matched_by: MatchedBy
    ratio: float | None = None
    album_ids: list[str] = Field(default_factory=list[str])
    sort: str | None = Field(default=None, description="Its sort name in the library, if any")


@dataclass
class _Entry:
    value: str
    key: str
    album_ids: set[str] = field(default_factory=set[str])
    mbid_albums: dict[str, set[str]] = field(default_factory=dict[str, set[str]])
    sort_albums: dict[str, set[str]] = field(default_factory=dict[str, set[str]])
    sorts: set[str] = field(default_factory=set[str])
    has_multi_credit: bool = False


class ArtistIndex:
    """Distinct values with their albums, MusicBrainz IDs and sort keys (ARTIST-VARIANTS-9)."""

    def __init__(self, rules: VariantRules, rows: Iterable[ArtistRow]) -> None:
        self.rules = rules
        self.entries: dict[str, _Entry] = {}
        for row in rows:
            value = row.value.strip()
            if not value or rules.is_ignored(value):
                continue
            entry = self.entries.get(value)
            if entry is None:
                entry = self.entries[value] = _Entry(value, rules.key(value))
            entry.album_ids.add(row.album_id)
            if row.multi_credit:
                entry.has_multi_credit = True
            if row.mbid:
                entry.mbid_albums.setdefault(row.mbid, set()).add(row.album_id)
            if row.sort and row.sort.strip():
                entry.sort_albums.setdefault(rules.key(row.sort), set()).add(row.album_id)
                entry.sorts.add(row.sort.strip())
        self.by_key: dict[str, list[_Entry]] = {}
        self.by_mbid: dict[str, list[_Entry]] = {}
        self.by_sort: dict[str, list[_Entry]] = {}
        self.by_word: dict[str, list[_Entry]] = {}
        for e in self.entries.values():
            self.by_key.setdefault(e.key, []).append(e)
            # ARTIST-VARIANTS-5b: match by MBID / sort only on single-value majority consensus
            if not e.has_multi_credit and len(e.mbid_albums) == 1:
                mbid, albums = next(iter(e.mbid_albums.items()))
                if len(albums) * 2 > len(e.album_ids):
                    self.by_mbid.setdefault(mbid, []).append(e)
            if len(e.sort_albums) == 1:
                sort_key, albums = next(iter(e.sort_albums.items()))
                if len(albums) * 2 > len(e.album_ids):
                    self.by_sort.setdefault(sort_key, []).append(e)
            if e.key:
                self.by_word.setdefault(e.key.split(" ", 1)[0], []).append(e)
        ordered = sorted(self.entries.values(), key=lambda e: len(e.key))
        self._lengths = [len(e.key) for e in ordered]
        self._by_length = ordered

    def __len__(self) -> int:
        return len(self.entries)

    def _fuzzy(self, key: str) -> Iterable[_Entry]:
        """Candidates sharing the first word, or of a key length within the band."""
        seen: set[str] = set()
        for e in self.by_word.get(key.split(" ", 1)[0], []):
            seen.add(e.value)
            yield e
        low = bisect.bisect_left(self._lengths, int(len(key) * (1 - _LENGTH_BAND)))
        high = bisect.bisect_right(self._lengths, int(len(key) * (1 + _LENGTH_BAND)) + 1)
        for e in self._by_length[low:high]:
            if e.value not in seen:
                yield e

    def find(
        self,
        value: str,
        *,
        mbids: Iterable[str] = (),
        sorts: Iterable[str] = (),
        exclude_album: str | None = None,
        memory: VariantMemory | None = None,
    ) -> list[ArtistVariant]:
        """Other spellings of ``value`` (ARTIST-VARIANTS-5 .. -7), strongest match first:
        key, MusicBrainz ID, sort name, then fuzzy by ratio. ``exclude_album`` is the album
        under review, whose own stored values don't count."""
        value = value.strip()
        if not value or self.rules.is_ignored(value):
            return []
        key = self.rules.key(value)
        found: dict[str, tuple[int, ArtistVariant]] = {}

        def add(entry: _Entry, how: MatchedBy, rank: int, ratio: float | None = None) -> None:
            if entry.value == value or entry.value in found:
                return
            ids = sorted(entry.album_ids - {exclude_album} if exclude_album else entry.album_ids)
            if not ids:
                return
            if memory is not None and memory.is_different(value, entry.value, self.rules):
                return
            found[entry.value] = (
                rank,
                ArtistVariant(
                    value=entry.value,
                    albums=len(ids),
                    matched_by=how,
                    ratio=round(ratio, 3) if ratio is not None else None,
                    album_ids=ids,
                    sort=min(entry.sorts) if len(entry.sort_albums) == 1 and entry.sorts else None,
                ),
            )

        for e in self.by_key.get(key, []):
            add(e, "key", 0)
        for m in {m for m in mbids if m}:
            for e in self.by_mbid.get(m, []):
                add(e, "mbid", 1)
        for s in {self.rules.key(s) for s in sorts if s and s.strip()}:
            for e in self.by_sort.get(s, []):
                add(e, "sort", 2)
        fuzzy = self.rules.fuzzy
        if fuzzy is not None and len(key) >= fuzzy.min_length:
            matcher = difflib.SequenceMatcher(None, "", key, autojunk=False)
            for e in self._fuzzy(key):
                if e.value in found or e.value == value or len(e.key) < fuzzy.min_length:
                    continue
                matcher.set_seq1(e.key)
                if matcher.real_quick_ratio() < fuzzy.threshold:
                    continue
                if matcher.quick_ratio() < fuzzy.threshold:
                    continue
                ratio = matcher.ratio()
                if ratio >= fuzzy.threshold:
                    add(e, "fuzzy", 3, ratio)
        return [
            v
            for _, v in sorted(
                found.values(), key=lambda rv: (rv[0], -(rv[1].ratio or 0), -rv[1].albums)
            )
        ]


# -- the album under review -----------------------------------------------------------

#: Sort and MusicBrainz ID fields of the artist fields beets knows (ARTIST-VARIANTS-5).
SORT_FIELD = {"albumartist": "albumartist_sort", "artist": "artist_sort",
              "albumartists": "albumartists_sort", "artists": "artists_sort"}  # fmt: skip
MBID_FIELD = {"albumartist": "mb_albumartistid", "artist": "mb_artistid",
              "albumartists": "mb_albumartistids", "artists": "mb_artistids"}  # fmt: skip
#: Every credited artist's ID and name, next to a single-valued field's first-artist ID:
#: beets puts only the first credited artist's ID in ``mb_albumartistid`` / ``mb_artistid``.
CREDIT_MBIDS = {"albumartist": "mb_albumartistids", "artist": "mb_artistids"}
CREDIT_VALUES = {"albumartist": "albumartists", "artist": "artists"}


def _list(value: object) -> list[str]:
    if value is None or value == "":
        return []
    if isinstance(value, list):
        return [str(v) for v in value if str(v).strip()]  # pyright: ignore[reportUnknownVariableType, reportUnknownArgumentType]
    return [str(value)]


def rows_of(fields: Mapping[str, object], field_name: str, album_id: str) -> list[ArtistRow]:
    """The rows one object's ``field_name`` gives: one per entry of a list field, with the
    matching entry of the MusicBrainz ID and sort lists (ARTIST-VARIANTS-4, -5a)."""
    values = _list(fields.get(field_name))
    mbids = _list(fields.get(MBID_FIELD.get(field_name, "")))
    sorts = _list(fields.get(SORT_FIELD.get(field_name, "")))
    credit_mbids = _list(fields.get(CREDIT_MBIDS.get(field_name, "")))
    credit_values = _list(fields.get(CREDIT_VALUES.get(field_name, "")))
    multi_credit = False
    if len(values) == 1 and (len(mbids) > 1 or len(credit_mbids) > 1 or len(credit_values) > 1):
        mbids = []  # a joined credit ("A & B", or a label such as "Collaboration"): no ID fits
        multi_credit = True
    elif len(values) > 1:
        if len(mbids) != len(values):
            mbids = []
        if len(sorts) != len(values):
            sorts = []
    return [
        ArtistRow(
            value=v,
            album_id=album_id,
            mbid=mbids[i] if i < len(mbids) else None,
            sort=sorts[i] if i < len(sorts) else None,
            multi_credit=multi_credit,
        )
        for i, v in enumerate(values)
    ]


def album_rows(
    rules: VariantRules,
    album_id: str,
    album: Mapping[str, object],
    items: Sequence[Mapping[str, object]],
) -> list[ArtistRow]:
    """Every configured field's rows on one album: album fields from the album, the rest
    from its items, each distinct row once."""
    out: dict[tuple[str, str | None, str | None, bool], ArtistRow] = {}
    for name in rules.fields:
        sources = [album] if name in album else items
        for src in sources:
            for row in rows_of(src, name, album_id):
                out.setdefault((row.value, row.mbid, row.sort, row.multi_credit), row)
    return list(out.values())


@dataclass(frozen=True)
class AlbumVariants:
    """What one album's values match: per own value, its library variants and the album's
    own other spellings (ARTIST-VARIANTS-8, -10)."""

    library: dict[str, list[ArtistVariant]]
    within: dict[str, list[ArtistVariant]]

    @property
    def any(self) -> bool:
        return any(self.library.values()) or any(self.within.values())


def album_variants(
    index: ArtistIndex,
    album_id: str,
    album: Mapping[str, object],
    items: Sequence[Mapping[str, object]],
    memory: VariantMemory | None = None,
) -> AlbumVariants:
    """ARTIST-VARIANTS-8 over the album's working values."""
    rules = index.rules
    rows = album_rows(rules, album_id, album, items)
    own = ArtistIndex(rules, [ArtistRow(r.value, f"{album_id}#{i}", r.mbid, r.sort, r.multi_credit)
                              for i, r in enumerate(rows)])  # fmt: skip
    library: dict[str, list[ArtistVariant]] = {}
    within: dict[str, list[ArtistVariant]] = {}
    for value in dict.fromkeys(r.value for r in rows):
        mine = [r for r in rows if r.value == value]
        mbids = [r.mbid for r in mine if r.mbid]
        sorts = [r.sort for r in mine if r.sort]
        library[value] = index.find(
            value, mbids=mbids, sorts=sorts, exclude_album=album_id, memory=memory
        )
        within[value] = [
            v.model_copy(update={"albums": 0, "album_ids": []})
            for v in own.find(value, mbids=mbids, sorts=sorts, memory=memory)
        ]
    return AlbumVariants(library, within)


# -- memory ---------------------------------------------------------------------------


class VariantMemory(BaseModel):
    """Remembered decisions (ARTIST-VARIANTS-13): pairs declared different artists and
    the spelling chosen per spelling key."""

    model_config = ConfigDict(extra="forbid")

    different: list[list[str]] = Field(default_factory=list[list[str]])
    preferred: dict[str, str] = Field(default_factory=dict[str, str])

    @field_validator("different")
    @classmethod
    def _pairs(cls, pairs: list[list[str]]) -> list[list[str]]:
        for p in pairs:
            if len(p) != 2:
                raise ValueError(f"different: {p!r} is not a pair")
        return pairs

    def is_different(self, a: str, b: str, rules: VariantRules) -> bool:
        """Compared by spelling key, in either order (ARTIST-VARIANTS-7)."""
        wanted = {rules.key(a), rules.key(b)}
        return any({rules.key(x), rules.key(y)} == wanted for x, y in self.different)


CarryKind = Literal["remember", "known_name", "different"]
VariantRenameState = Literal["pending", "applied", "dropped"]


class VariantMove(BaseModel):
    """One library album folder a rename moves (ARTIST-VARIANTS-12b)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    album_id: str
    label: str
    src_dir: str
    dst_dir: str
    files: int = 0


class VariantCarry(BaseModel):
    """Something remembered under the old spelling that moves to the new one
    (ARTIST-VARIANTS-12e): remember-file decisions, a known name, different pairs."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: CarryKind
    file: str | None = Field(default=None, description="remember: relative to rules/")
    count: int = Field(default=0, description="Decisions (remember) or pairs (different)")


class PendingVariantRename(BaseModel):
    """A deferred library rename attached to a ``library.move`` FileChangeSet
    (ARTIST-VARIANTS-12h, LIBRARY-MOVE-20)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    review_id: str
    variant_step_id: str
    move_step_id: str
    field: str
    old: str
    new: str
    sort_field: str | None = None
    sort: str | None = None
    album_ids: list[str] = Field(default_factory=list[str])
    albums: list[str] = Field(default_factory=list[str])
    moves: list[VariantMove] = Field(default_factory=list[VariantMove])
    move_problems: list[str] = Field(default_factory=list[str])
    carry: list[VariantCarry] = Field(default_factory=list[VariantCarry])
    spelling_changed: bool = Field(
        default=False,
        description="True when the album's own value for field changed since variant_step_id",
    )
    current_value: str | None = Field(
        default=None,
        description="The album's current value for field when planned (shown if spelling_changed)",
    )

    def has_work(self) -> bool:
        """Whether accepting it changes anything in the library or memory files
        (LIBRARY-MOVE-20a)."""
        return bool(self.album_ids or self.moves or self.carry)


__all__ = [
    "CREDIT_MBIDS",
    "CREDIT_VALUES",
    "MBID_FIELD",
    "SORT_FIELD",
    "AlbumVariants",
    "ArtistIndex",
    "ArtistRow",
    "ArtistVariant",
    "CarryKind",
    "FuzzyRules",
    "MatchedBy",
    "PendingVariantRename",
    "VariantCarry",
    "VariantMemory",
    "VariantMove",
    "VariantRenameState",
    "VariantRules",
    "album_rows",
    "album_variants",
    "rows_of",
]
