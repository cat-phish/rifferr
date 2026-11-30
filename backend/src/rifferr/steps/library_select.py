"""The ``library.select`` step (F-IN-PLACE): pick albums already in the library by a beets
query, so the rest of the workflow works on them in place.

It changes nothing (IN-PLACE-1). Each picked album becomes a lane at the next step
(IN-PLACE-3); albums another unfinished run holds are skipped as ``busy`` (IN-PLACE-4).
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator

from rifferr.backends.base import BackendCapabilities
from rifferr.core.selection import Selection
from rifferr.core.snapshot import AlbumSnapshot, label
from rifferr.engine import StepContext, StepResult
from rifferr.engine.steps import StepFailure

DEFAULT_LIMIT = 200
MAX_LIMIT = 10000


class SelectParams(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    query: str = Field(default="", description="A beets query (album scope); default all albums")
    limit: int | str | None = Field(
        default=None,
        description=f"Albums per run, 1 to {MAX_LIMIT}, or a {{{{ }}}} expression; "
        f"default {DEFAULT_LIMIT}",
    )
    all_: bool = Field(default=False, alias="all", description="Take every match (no limit)")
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


def _sort_value(album: AlbumSnapshot, field: str) -> tuple[int, Any]:
    value = album.fields.get(field)
    if value is None or value == "":
        return (1, "")  # empty values last
    return (0, value if isinstance(value, (int, float)) else str(value).casefold())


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
        # shortcut: reads every match to sort in Python (any backend); a backend sort if
        # whole-library selects get slow.
        matched = ctx.backend.query(Selection(query=params.query))
        field, descending = params.order[:-1], params.order.endswith("-")
        present = [a for a in matched if a.fields.get(field) not in (None, "")]
        empty = [a for a in matched if a.fields.get(field) in (None, "")]
        present.sort(key=lambda a: _sort_value(a, field), reverse=descending)
        busy = ctx.busy_albums()
        seen = ctx.seen_albums() if params.skip_seen else set[str]()
        selected: dict[str, str] = {}
        skipped = 0
        already = 0
        for album in present + empty:
            if limit is not None and len(selected) >= limit:
                break
            if album.id in seen:
                already += 1
                continue
            if album.id in busy:
                skipped += 1
                ctx.log(f"busy: {label(album)} (run {busy[album.id]})")
                continue
            selected[album.id] = label(album)
        if not selected:
            ctx.log("nothing to do: no album matches" if not matched else "nothing to do")
        else:
            ctx.log(f"selected {len(selected)} of {len(matched)} matching album(s)")
        if already:
            ctx.log(f"skipped {already} album(s) an earlier run already had (skip_seen)")
        return StepResult(
            outputs={
                "selected": len(selected),
                "matched": len(matched),
                "busy": skipped,
                "seen": already,
            },
            selected=selected,
        )
