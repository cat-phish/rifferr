"""Which albums or items a step acts on (BACKEND-5)."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

Scope = Literal["album", "item"]


class Selection(BaseModel):
    """A backend query plus a scope, optionally restricted to one run.

    - ``scope="album"``: the query is matched against album fields; matching
      albums are returned with all their items.
    - ``scope="item"``: the query is matched against item fields; albums that
      have at least one matching item are returned with only those items.
    - ``run_id``: only albums carrying this run's marker (albums the run
      imported or touched). A step's default selection is ``for_run(run_id)``.
    - ``run_ids``: like ``run_id`` for several runs: albums carrying any of their
      markers (a chunk of a batch step, F-BATCH-STEPS BATCH-STEPS-12).
    - ``ids``: only the albums (scope ``album``) or items (scope ``item``) with these
      backend ids, e.g. to read the current values of a ChangeSet's targets.
    - ``album_ids``: only albums with these backend ids, in either scope (with
      ``scope="item"``, only their items). A pass of a step uses it to act on its
      lanes' albums only (C-LANES LANES-3).
    - ``exclude_album_ids``: never these albums, in either scope.
    - ``order``: ``field+`` or ``field-``, the album field to sort by; albums without a
      value come last either way. Default: the backend's own order.
    - ``limit``: at most this many albums, the first ones in the backend's order; snapshots
      are built only for those (TAG-GRID-2: a large library's grid page).
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    query: str = ""
    scope: Scope = "album"
    run_id: str | None = None
    run_ids: tuple[str, ...] | None = Field(default=None, min_length=1)
    ids: tuple[str, ...] | None = None
    album_ids: tuple[str, ...] | None = None
    exclude_album_ids: tuple[str, ...] | None = None
    order: str | None = Field(default=None, pattern=r"^[A-Za-z_][A-Za-z0-9_]*[+-]$")
    limit: int | None = Field(default=None, ge=1)

    @property
    def is_plain_all_albums(self) -> bool:
        return (
            self.scope == "album"
            and not self.query.strip()
            and self.runs is None
            and self.ids is None
            and self.album_ids is None
            and not self.exclude_album_ids
            and self.order is None
        )

    @classmethod
    def for_run(cls, run_id: str) -> Selection:
        return cls(run_id=run_id)

    @property
    def runs(self) -> tuple[str, ...] | None:
        """``run_id`` and ``run_ids`` together: the runs whose albums are allowed, or None
        for no run restriction."""
        if self.run_id is None:
            return self.run_ids
        return (self.run_id, *(self.run_ids or ()))


def ordered[T](rows: Iterable[T], value: Callable[[T, str], object], order: str) -> list[T]:
    """``rows`` sorted by ``Selection.order``: ``value(row, field)`` ascending (``+``) or
    descending (``-``), text case-insensitive, rows without a value last."""
    field, descending = order[:-1], order.endswith("-")
    present: list[tuple[Any, T]] = []
    empty: list[T] = []
    for row in rows:
        v = value(row, field)
        if v is None or v == "":
            empty.append(row)
        else:
            present.append((v if isinstance(v, int | float) else str(v).casefold(), row))
    present.sort(key=lambda pair: pair[0], reverse=descending)
    return [row for _, row in present] + empty
