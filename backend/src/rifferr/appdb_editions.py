"""Edition reviews (F-EDITION-RENAMES) in the app DB, and the library copies' renames
they leave pending for the named ``library.move`` step (EDITION-RENAMES-6)."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable
from typing import TYPE_CHECKING, Any

from rifferr.appdb import LIVE
from rifferr.core.edition_reviews import EditionReview

if TYPE_CHECKING:
    from rifferr.appdb import AppDB


class EditionResolvedError(ValueError):
    """The edition review isn't pending any more (decided once)."""

    def __init__(self, review_id: str, state: str) -> None:
        super().__init__(f"edition review {review_id} is already {state}")


class EditionBusyError(ValueError):
    """Another job is deciding or comparing the review right now."""

    def __init__(self, review_id: str) -> None:
        super().__init__(f"edition review {review_id} is being worked on")


class AppEditionReviews:
    """``EditionReviewStore`` backed by the ``edition_reviews`` table."""

    def __init__(self, db: AppDB) -> None:
        self.db = db

    @property
    def _conn(self) -> sqlite3.Connection:
        return self.db._conn  # pyright: ignore[reportPrivateUsage]

    def add(self, review: EditionReview) -> None:
        self._conn.execute(
            "INSERT INTO edition_reviews (id, profile, run_id, step_id, album_id, state, body,"
            " created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                review.id,
                review.profile,
                review.run_id,
                review.step_id,
                review.album_id,
                review.state,
                review.model_dump_json(),
                review.created_at.isoformat(),
            ),
        )

    def get(self, review_id: str) -> EditionReview | None:
        row = self._conn.execute(
            "SELECT body FROM edition_reviews WHERE id = ?", (review_id,)
        ).fetchone()
        return EditionReview.model_validate_json(row["body"]) if row else None

    def _where(
        self, sql: str, args: list[Any], order: str = "created_at, id"
    ) -> list[EditionReview]:
        rows = self._conn.execute(f"{sql} ORDER BY {order}", args).fetchall()
        return [EditionReview.model_validate_json(r["body"]) for r in rows]

    def pending(self, profile: str | None = None, run_id: str | None = None) -> list[EditionReview]:
        """Pending reviews, oldest first."""
        sql, args = "SELECT body FROM edition_reviews WHERE state = 'pending'", list[Any]()
        if profile is not None:
            sql, args = sql + " AND profile = ?", [*args, profile]
        if run_id is not None:
            sql, args = sql + " AND run_id = ?", [*args, run_id]
        return self._where(sql, args)

    def claim(self, review_id: str, job: str) -> EditionReview:
        """Reserve a pending review for one job. Raises ``KeyError`` (unknown),
        ``EditionResolvedError`` (not pending) or ``EditionBusyError`` (claimed)."""
        cur = self._conn.execute(
            "UPDATE edition_reviews SET claim = ? WHERE id = ? AND state = 'pending'"
            " AND claim IS NULL",
            (job, review_id),
        )
        review = self.get(review_id)
        if review is None:
            raise KeyError(review_id)
        if cur.rowcount != 1:
            if review.state != "pending":
                raise EditionResolvedError(review_id, review.state)
            raise EditionBusyError(review_id)
        return review

    def set_claim(self, review_id: str, job: str | None) -> None:
        self._conn.execute("UPDATE edition_reviews SET claim = ? WHERE id = ?", (job, review_id))

    def save(self, review: EditionReview) -> None:
        """Save a pending review's new comparison; its claim, if any, stays."""
        self._conn.execute(
            "UPDATE edition_reviews SET body = ? WHERE id = ? AND state = 'pending'",
            (review.model_dump_json(), review.id),
        )

    def release(self, review: EditionReview) -> None:
        """Save ``review`` and drop the claim."""
        self._conn.execute(
            "UPDATE edition_reviews SET state = ?, body = ?, claim = NULL WHERE id = ?",
            (review.state, review.model_dump_json(), review.id),
        )

    def cancel_for_run(self, run_id: str) -> list[str]:
        """Cancel the run's pending reviews (a cancelled or finished run). Returns ids."""
        cancelled: list[str] = []
        for review in self.pending(run_id=run_id):
            review.state = "cancelled"
            self.release(review)
            cancelled.append(review.id)
        return cancelled

    def with_pending_renames(
        self, profile: str, *, album_id: str | None = None, move_step_id: str | None = None
    ) -> list[EditionReview]:
        """Applied reviews with a library rename still ``pending``, on an open lane of an
        unfinished run (EDITION-RENAMES-6). A lane that failed, was rejected or cancelled
        never shows here, so its renames can't run even before they are dropped."""
        sql = (
            "SELECT e.body FROM edition_reviews AS e"
            " JOIN run_lanes AS l ON l.run_id = e.run_id AND l.key = e.album_id"
            " JOIN jobs AS j ON j.run_id = e.run_id AND j.kind = 'run'"
            " WHERE e.state = 'applied' AND e.profile = ?"
            " AND EXISTS (SELECT 1 FROM json_each(e.body, '$.renames') AS r"
            " WHERE json_extract(r.value, '$.state') = 'pending')"
            " AND l.state IN ('active', 'waiting')"
            f" AND j.state IN {LIVE}"
        )
        args: list[Any] = [profile]
        if album_id is not None:
            sql, args = sql + " AND e.album_id = ?", [*args, album_id]
        found = self._where(sql, args, "e.created_at, e.id")
        if move_step_id is None:
            return found
        return [r for r in found if r.move_with == move_step_id]

    def applied(self, run_id: str, album_id: str | None = None) -> list[EditionReview]:
        """The run's applied reviews (Apply renames), oldest first."""
        sql, args = (
            "SELECT body FROM edition_reviews WHERE state = 'applied' AND run_id = ?",
            [run_id],
        )
        if album_id is not None:
            sql, args = sql + " AND album_id = ?", [*args, album_id]
        return self._where(sql, list[Any](args))

    def for_move_changeset(self, changeset_id: str) -> list[EditionReview]:
        """Applied reviews whose library renames ran with the move ``changeset_id``
        (EDITION-RENAMES-7: undone together with it)."""
        return self._where(
            "SELECT body FROM edition_reviews WHERE state = 'applied'"
            " AND EXISTS (SELECT 1 FROM json_each(body, '$.renames') AS r"
            " WHERE json_extract(r.value, '$.move_changeset_id') = ?)",
            [changeset_id],
        )

    def drop_renames(
        self, run_id: str, album_ids: Iterable[str] | None = None, *, steps: set[str] | None = None
    ) -> int:
        """Mark the pending library renames of ``run_id``'s applied reviews ``dropped``:
        for ``album_ids`` only, or reviews whose step is in ``steps`` (a reopen to or
        before it). The library copies stay untouched (EDITION-RENAMES-6). A reopen of
        only the named move (its step in ``steps``, the review's not) puts its applied
        renames back to ``pending``: the undo reversed them and the move runs them again."""
        wanted = set(album_ids) if album_ids is not None else None
        rows = self._conn.execute(
            "SELECT body FROM edition_reviews WHERE run_id = ? AND state = 'applied'", (run_id,)
        ).fetchall()
        dropped = 0
        for row in rows:
            review = EditionReview.model_validate_json(row["body"])
            if wanted is not None and review.album_id not in wanted:
                continue
            if steps is not None and review.step_id not in steps:
                if review.move_with in steps and self._reset(review):
                    self.release(review)
                continue
            pending = [r for r in review.renames if r.state == "pending"]
            for rename in pending:
                rename.state = "dropped"
            if pending:
                self.release(review)
                dropped += len(pending)
        return dropped

    @staticmethod
    def _reset(review: EditionReview) -> bool:
        ran = [r for r in review.renames if r.applied_ids or r.state == "applied"]
        for rename in ran:
            rename.state, rename.applied_ids, rename.move_changeset_id = "pending", [], None
        return bool(ran)
