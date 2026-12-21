"""The ``covers.search`` step (S-COVERS-SEARCH COVERS-SEARCH-12 to -15).

Once per album: skip albums that already have art, search the profile's cover providers,
and either take the best image (``choose: auto``) or leave the album in the review queue
to pick one (``choose: review``). A chosen image goes into the profile's art store and is
proposed as a ChangeSet on the album's ``art_sha256``, so it is journaled, reviewable and
undoable like any tag change.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field, field_validator

from rifferr.artstore import ArtStore
from rifferr.backends.base import BackendCapabilities, LibraryBackend, TemplateError
from rifferr.core.changeset import ChangeSetProposal, ProposedFieldChange, TargetRef
from rifferr.core.covers import (
    ART_FIELD,
    CoverCandidate,
    CoverQuery,
    CoverSettings,
    RankedCandidate,
    filename_glob_order,
    parse_size,
    size_score,
)
from rifferr.core.duration import parse_duration
from rifferr.core.profile import Profile
from rifferr.core.search_name import search_name
from rifferr.core.snapshot import AlbumSnapshot, label
from rifferr.core.workflow.template_fields import TEMPLATE_EXTRA
from rifferr.covers.base import CoverProvider
from rifferr.covers.cache import CoverCache
from rifferr.covers.providers import local_paths
from rifferr.covers.registry import load_providers
from rifferr.covers.search import (
    DownloadError,
    Image,
    SearchResult,
    download,
    plan,
    search,
)
from rifferr.engine import StepContext, StepResult
from rifferr.engine.steps import CoverRequest, StepFailure

MAX_KEPT: Final = 60
"""Candidates stored with a cover review, plus any remaining local images."""
QueryField = Literal[
    "artist",
    "album",
    "year",
    "catalognum",
    "barcode",
    "mb_albumid",
    "mb_releasegroupid",
    "discogs_albumid",
]
#: Backend templates (beets syntax) that fill each query field by default (COVERS-SEARCH-2).
_PLAIN_FIELD = re.compile(r"\$(\w+)")
DEFAULT_QUERY: Final[dict[str, str]] = {
    "artist": "$albumartist",
    "album": "$album",
    "year": "$year",
    "catalognum": "$catalognum",
    "barcode": "$barcode",
    "mb_albumid": "$mb_albumid",
    "mb_releasegroupid": "$mb_releasegroupid",
    "discogs_albumid": "$discogs_albumid",
}


class CoversSearchParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    only_missing: bool = Field(default=True, description="Skip albums that already have art")
    local_counts: bool = Field(
        default=True,
        description="With only_missing: an adoptable image in the album folder counts as art",
    )
    adopt_local: bool = Field(
        default=True,
        description="A folder image counted as art becomes the album's art (a ChangeSet)",
    )
    adopt_names: list[str] = Field(
        default=["cover.*", "folder.*"],
        description="Ordered case-insensitive file-name globs for automatic local cover selection",
    )
    choose: Literal["auto", "review"] = Field(
        default="auto", description="auto: take the best cover; review: always ask"
    )
    min_score: float = Field(default=0.6, ge=0, description="Lowest score auto may take")
    max_tries: int = Field(default=3, ge=1, le=20, description="Images auto downloads at most")
    on_none: Literal["review", "skip", "fail"] = Field(
        default="review", description="When auto finds no cover good enough"
    )
    providers: list[str] | None = Field(
        default=None, description="Providers to ask, in order (default: the profile's)"
    )
    query: dict[QueryField, str] = Field(
        default_factory=dict[QueryField, str],
        description="Backend templates for the query fields (beets: $albumartist ...)",
        json_schema_extra=TEMPLATE_EXTRA,
    )
    refresh: bool = Field(default=False, description="Ignore cached search results")

    @field_validator("adopt_names")
    @classmethod
    def _plain_globs(cls, names: list[str]) -> list[str]:
        for name in names:
            if not name.strip() or name in (".", "..") or any(c in name for c in "/\\:\0"):
                raise ValueError("adopt_names must contain file-name globs without paths")
        return names


@dataclass(frozen=True)
class Choice:
    candidate: RankedCandidate
    image: Image
    score: float


HttpFactory = Callable[[], httpx.AsyncClient]


class CoversSearchStep:
    name = "covers.search"
    waits = "always"  # may put items in the review queue (UI-REFRESH-13)
    params_model = CoversSearchParams
    requires = BackendCapabilities(query=True, templates=True, apply=True, art=True)
    default_apply = "auto"  # COVERS-SEARCH-15, Open question 5

    def __init__(
        self,
        providers: Mapping[str, CoverProvider] | None = None,
        http: HttpFactory = httpx.AsyncClient,
        cache_root: Path | None = None,
        art_root: Path | None = None,
    ) -> None:
        self._providers = dict(providers) if providers is not None else None
        self._http = http
        self._cache_root = cache_root
        self._art_root = art_root

    def providers(self) -> dict[str, CoverProvider]:
        if self._providers is None:
            self._providers, _ = load_providers()
        return self._providers

    async def run(self, ctx: StepContext) -> StepResult:
        with ctx.backend.session():  # one library for the whole step (BEETS-IMPORT-14b)
            return await self._execute(ctx)

    async def _execute(self, ctx: StepContext) -> StepResult:
        params = ctx.params
        assert isinstance(params, CoversSearchParams)
        settings = ctx.profile_settings.covers if ctx.profile_settings else CoverSettings()
        providers = self.providers()
        unknown = [n for n in plan(settings, params.providers).order if n not in providers]
        if unknown:
            raise StepFailure(f"no cover provider named {', '.join(unknown)}")
        from rifferr.profile_store import art_store_path, covers_cache_path
        from rifferr.search_names import album_patterns

        # COVERS-SEARCH-31: read once per step, as the workflow files don't change mid-step.
        profile = ctx.profile_settings
        strip = (
            album_patterns(profile)
            if isinstance(profile, Profile)
            else profile.search.album_strip
            if profile
            else []
        )

        store = ArtStore(self._art_root or art_store_path(ctx.profile))
        cache = CoverCache(
            self._cache_root or covers_cache_path(),
            ttl=parse_duration(settings.cache_ttl),
            max_bytes=parse_size(settings.cache_max),
        )
        counts = {"chosen": 0, "skipped": 0, "review": 0, "none": 0}

        def secret(name: str) -> str | None:
            try:
                return ctx.secret(name).reveal()
            except StepFailure:
                return None

        async with self._http() as client:
            for album in ctx.albums():
                if ctx.cancelled:
                    break
                name = label(album, fill_missing_album_fields=True)
                current = album.fields.get(ART_FIELD)
                if params.only_missing and current:
                    counts["skipped"] += 1
                    ctx.log(f"{name}: has art, skipped", target=album.id)
                    continue
                local = (
                    await _local(album, settings, params, providers, client)
                    if params.only_missing and params.local_counts
                    else None
                )
                if local is not None:
                    counts["skipped"] += 1
                    if not params.adopt_local:
                        ctx.log(f"{name}: has art, skipped", target=album.id)
                        continue
                    path, image = local
                    width, height = image.info.width, image.info.height
                    sha, _ = store.put(image.data)
                    ctx.propose(
                        ChangeSetProposal(
                            changes=[
                                ProposedFieldChange(
                                    field=ART_FIELD, new=sha, old=None, art_source=path.name
                                )
                            ],
                            rationale=f"the album's own {path.name} ({width}x{height})",
                        ),
                        current=TargetRef(scope="album", id=album.id),
                    )
                    ctx.log(
                        f"{name}: has art {path.name} ({width}x{height}), used as the cover",
                        target=album.id,
                    )
                    continue
                query = build_query(ctx, album, params.query)
                query = query.model_copy(update={"album": search_name(query.album, strip)})
                result = await search(
                    query,
                    settings,
                    providers,
                    client,
                    cache=cache,
                    only=params.providers,
                    refresh=params.refresh,
                    secret=secret,
                )
                _log_search(ctx, album, name, result)
                old = current if isinstance(current, str) else None
                if params.choose == "review":
                    self._review(ctx, album, name, query, result, old, "choose: review")
                    counts["review"] += 1
                    continue
                choice = await choose(
                    ctx, result, settings, providers, client, cache, params, album
                )
                if choice is not None:
                    sha, _ = store.put(choice.image.data)
                    info = choice.image.info
                    ctx.propose(
                        ChangeSetProposal(
                            changes=[
                                ProposedFieldChange(
                                    field=ART_FIELD,
                                    new=sha,
                                    old=old,
                                    art_source=choice.candidate.local_name,
                                )
                            ],
                            rationale=(
                                f"cover from {choice.candidate.provider} "
                                f"({info.width}x{info.height}, score {choice.score:.2f})"
                                + (
                                    f": {choice.candidate.source_url}"
                                    if choice.candidate.source_url
                                    else ""
                                )
                            ),
                        ),
                        current=TargetRef(scope="album", id=album.id),
                    )
                    ctx.log(
                        f"{name}: chose {choice.candidate.provider} {info.width}x{info.height}"
                        f" (score {choice.score:.2f})",
                        target=album.id,
                    )
                    counts["chosen"] += 1
                    continue
                counts["none"] += 1
                why = f"no cover scored {params.min_score:g} or more"
                if params.on_none == "review":
                    self._review(ctx, album, name, query, result, old, why)
                    counts["review"] += 1
                elif params.on_none == "fail":
                    ctx.fail_target(album.id, why)
                else:
                    ctx.log(f"{name}: {why}; skipped", target=album.id)
        return StepResult(outputs=dict(counts))

    @staticmethod
    def _review(
        ctx: StepContext,
        album: AlbumSnapshot,
        name: str,
        query: CoverQuery,
        result: SearchResult,
        old: str | None,
        reason: str,
    ) -> None:
        candidates = result.ranking.ranked + result.ranking.hidden
        ctx.request_cover(
            CoverRequest(
                album_id=album.id,
                label=name,
                query=query,
                candidates=[
                    c for i, c in enumerate(candidates) if i < MAX_KEPT or c.path is not None
                ],
                dropped=result.ranking.dropped,
                old_sha256=old,
                reason=reason,
            )
        )
        ctx.log(f"{name}: waiting for a cover choice in the review queue", target=album.id)


async def _local(
    album: AlbumSnapshot,
    settings: CoverSettings,
    params: CoversSearchParams,
    providers: Mapping[str, CoverProvider],
    client: httpx.AsyncClient,
) -> tuple[Path, Image] | None:
    """The first named, readable image that passes the automatic cover filters."""
    local = settings.provider("local")
    if local is None or not local.enabled or not params.adopt_names:
        return None
    for path in local_paths(album.path, params.adopt_names):
        candidate = CoverCandidate.make("local", path=str(path), match_confidence=1)
        try:
            image = await download(candidate, settings, providers, client)
        except DownloadError:
            continue
        return path, image
    return None


def build_query(
    ctx: StepContext, album: AlbumSnapshot, mapping: Mapping[QueryField, str]
) -> CoverQuery:
    """COVERS-SEARCH-2: each field from a backend template on the album."""
    try:
        return album_query(ctx.backend, album, mapping)
    except QueryTemplateError as exc:
        raise StepFailure(str(exc)) from None


class QueryTemplateError(Exception):
    """A query field's template failed on the album."""


def album_query(
    backend: LibraryBackend,
    album: AlbumSnapshot,
    mapping: Mapping[QueryField, str] | None = None,
) -> CoverQuery:
    """The cover query of ``album``: each field from a backend template (COVERS-SEARCH-2,
    COVER-PICKER-2). Raises ``QueryTemplateError``."""
    values: dict[str, object] = {"folder": album.path}
    for name, template in {**DEFAULT_QUERY, **(mapping or {})}.items():
        plain = _PLAIN_FIELD.fullmatch(template)
        value = album.fields.get(plain[1]) if plain else None
        try:
            # A text field alone is its own value in beets; skip the backend round trip.
            text = (value if isinstance(value, str) else backend.evaluate(template, album)).strip()
        except TemplateError as exc:
            raise QueryTemplateError(f"query.{name}: {exc}") from None
        if name == "year":
            values[name] = int(text) if text.isdigit() and int(text) > 0 else None
        elif name in ("artist", "album"):
            values[name] = text
        else:
            values[name] = text or None
    return CoverQuery.model_validate(values)


def _log_search(ctx: StepContext, album: AlbumSnapshot, label: str, result: SearchResult) -> None:
    for s in result.statuses:
        detail = f": {s.message}" if s.message else ""
        cached = " (cached)" if s.cached else ""
        stream = "error" if s.state == "failed" else "info"
        ctx.log(f"{label}: {s.name} {s.state}, {s.count} found{cached}{detail}", stream, album.id)
    for provider, reasons in result.ranking.dropped.items():
        text = ", ".join(f"{n} {r}" for r, n in sorted(reasons.items()))
        ctx.log(f"{label}: {provider}: dropped {text}", target=album.id)


async def choose(
    ctx: StepContext,
    result: SearchResult,
    settings: CoverSettings,
    providers: Mapping[str, CoverProvider],
    client: httpx.AsyncClient,
    cache: CoverCache,
    params: CoversSearchParams,
    album: AlbumSnapshot,
) -> Choice | None:
    """COVERS-SEARCH-13: the best candidate scoring at least ``min_score`` at its real size.

    Candidates are tried best first. One whose size the provider didn't give is
    downloaded to learn it and ranked again; at most ``max_tries`` downloads."""
    weights = plan(settings, params.providers).weights
    pool: list[tuple[float, int, RankedCandidate, Image | None]] = []
    named: list[tuple[tuple[int, str, str], int, RankedCandidate]] = []
    for i, c in enumerate(result.ranking.ranked):
        score = _upper(c, weights)
        if c.path is None:
            pool.append((score, i, c, None))
        elif album.path and Path(c.path).parent == Path(album.path) and score >= params.min_score:
            name_order = filename_glob_order(Path(c.path).name, params.adopt_names)
            if name_order is not None:
                named.append((name_order, i, c))
    local_candidates = iter(sorted(named))

    def next_local() -> None:
        entry = next(local_candidates, None)
        if entry is not None:
            _, i, c = entry
            pool.append((_upper(c, weights), i, c, None))

    # Only the first eligible local candidate competes with online results.
    next_local()
    tries = 0
    while pool:
        pool.sort(key=lambda e: (-e[0], e[1]))
        score, order, c, image = pool.pop(0)
        if score < params.min_score:
            return None  # sorted: nothing after it scores more
        if image is not None:
            return Choice(c, image, score)
        if tries >= params.max_tries:
            return None
        tries += 1
        try:
            got = await download(c, settings, providers, client, cache=cache)
        except DownloadError as exc:
            ctx.log(f"{c.provider}: {exc}", "error", album.id)
            if c.path is not None:
                next_local()
            continue
        real = round(
            weights.get(c.provider, 1.0)
            * c.match_confidence
            * size_score(got.info.width, got.info.height, settings),
            4,
        )
        if c.path is not None and real < params.min_score:
            next_local()
        else:
            pool.append((real, order, c, got))
    return None


def _upper(c: RankedCandidate, weights: Mapping[str, float]) -> float:
    """The score a candidate can reach: its own when its size is known, else as if its
    image were big enough (its download decides)."""
    if c.width is not None and c.height is not None:
        return c.score
    return round(weights.get(c.provider, 1.0) * c.match_confidence, 4)
