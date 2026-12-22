"""The ``library.select`` step (F-IN-PLACE): pick albums already in the library by a beets
query, so the rest of the workflow works on them in place.

It changes nothing (IN-PLACE-1). Each picked album becomes a lane at the next step
(IN-PLACE-3); albums another unfinished run holds are skipped as ``busy`` (IN-PLACE-4).
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, model_validator

from rifferr.backends.base import BackendCapabilities
from rifferr.core.selection import Scope, Selection
from rifferr.core.snapshot import label
from rifferr.engine import StepContext, StepResult
from rifferr.engine.steps import StepFailure

DEFAULT_LIMIT = 200
MAX_LIMIT = 10000


class SelectParams(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    scope: Scope = "album"
    query: str = Field(
        default="", description="Select albums matching this query or containing matching items"
    )
    limit: int | str | None = Field(
        default=None,
        description=f"Albums per run, 1 to {MAX_LIMIT}, or a {{{{ }}}} expression; "
        f"default {DEFAULT_LIMIT}",
    )
    all_: bool = Field(default=False, alias="all", description="Take every match (no limit)")
    album_ids: list[str] | None = Field(
        default=None,
        min_length=1,
        max_length=MAX_LIMIT,
        description="Only these albums (backend album ids), e.g. the rows ticked on the "
        "Library page (LIBRARY-HUB-20)",
    )
    skip_seen: bool = Field(
        default=False,
        description="Skip albums an earlier run of this workflow already had, whatever "
        "happened to them (accepted, rejected or failed); cancelled runs don't count",
    )
    order: str = Field(
        default="added+",
        pattern=r"^[A-Za-z_][A-Za-z0-9_]*[+-]$",
        description="Sort before the limit: a field and + (ascending) or - (descending)",
    )

    @model_validator(mode="after")
    def _limit_or_all(self) -> SelectParams:
        if self.all_ and self.limit is not None:
            raise ValueError("give either limit or all: true, not both")
        if isinstance(self.limit, str) and "{{" not in self.limit:
            _limit(self.limit)  # a plain string must be a number now
        if isinstance(self.limit, int):
            _limit(self.limit)
        return self


def _limit(value: int | str) -> int:
    try:
        n = int(value)
    except ValueError:
        raise ValueError(f"limit must be a whole number, not {value!r}") from None
    if not 1 <= n <= MAX_LIMIT:
        raise ValueError(f"limit must be 1 to {MAX_LIMIT}, not {n}")
    return n


class LibrarySelectStep:
    name = "library.select"
    params_model = SelectParams
    requires = BackendCapabilities(query=True)
    run_level = True
    selects = True
    accepts_when = False

    async def run(self, ctx: StepContext) -> StepResult:
        params = ctx.params
        assert isinstance(params, SelectParams)
        try:
            limit = None if params.all_ else _limit(params.limit or DEFAULT_LIMIT)
        except ValueError as exc:
            raise StepFailure(str(exc)) from None
        # Only the batch gets snapshots (a whole library's take minutes); the counts
        # and sort read the backend's own fields (C-BACKEND BACKEND-5).
        ids = tuple(params.album_ids) if params.album_ids is not None else None
        base = Selection(query=params.query, scope=params.scope, album_ids=ids)
        busy = ctx.busy_albums()
        seen = ctx.seen_albums() if params.skip_seen else set[str]()
        matched = ctx.backend.count(base)
        already = (
            ctx.backend.count(base.model_copy(update={"album_ids": tuple(seen)})) if seen else 0
        )
        busy_ids = tuple(set(busy) - seen)
        busy_hits = (
            ctx.backend.query(base.model_copy(update={"album_ids": busy_ids})) if busy_ids else []
        )
        for album in busy_hits:
            ctx.log(f"busy: {label(album)} (run {busy[album.id]})")
        skipped = len(busy_hits)
        chosen = ctx.backend.query(
            base.model_copy(
                update={
                    "order": params.order,
                    "exclude_album_ids": tuple(seen | set(busy)) or None,
                    "limit": limit,
                }
            )
        )
        selected = {album.id: label(album) for album in chosen}
        if not selected:
            ctx.log("nothing to do: no album matches" if not matched else "nothing to do")
        else:
            ctx.log(f"selected {len(selected)} of {matched} matching album(s)")
        if already:
            ctx.log(f"skipped {already} album(s) an earlier run already had (skip_seen)")
        return StepResult(
            outputs={
                "selected": len(selected),
                "matched": matched,
                "busy": skipped,
                "seen": already,
            },
            selected=selected,
        )
