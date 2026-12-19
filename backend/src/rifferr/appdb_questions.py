"""Questions asked on choice reviews (F-REVIEW-ASK) in the app DB. Kept out of
``appdb.py``.

A trigger in migration 031 deletes a review's questions as soon as the review stops
waiting, so every decision path cleans up (REVIEW-ASK-5).
"""

from __future__ import annotations

import sqlite3
from collections.abc import Collection
from typing import TYPE_CHECKING

from rifferr.core.review_ask import QUESTIONS_KEPT, ChoiceQuestion

if TYPE_CHECKING:
    from rifferr.appdb import AppDB


class AppChoiceQuestions:
    """The newest ``QUESTIONS_KEPT`` questions of each waiting choice review."""

    def __init__(self, db: AppDB) -> None:
        self.db = db

    @property
    def _conn(self) -> sqlite3.Connection:
        return self.db._conn  # pyright: ignore[reportPrivateUsage]

    def add(self, review_id: str, q: ChoiceQuestion) -> bool:
        """Store ``q`` and drop the oldest beyond the limit, in one transaction. False (and
        nothing stored) when the review isn't waiting any more: an answer that arrives
        after the decision mustn't bring questions back (REVIEW-ASK-5)."""
        with self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            cur = self._conn.execute(
                "INSERT INTO choice_questions (id, review_id, body, at)"
                " SELECT ?, ?, ?, ? WHERE EXISTS"
                " (SELECT 1 FROM choice_reviews WHERE id = ? AND state = 'pending')",
                (q.id, review_id, q.model_dump_json(), q.at.isoformat(), review_id),
            )
            if cur.rowcount != 1:
                return False
            self._conn.execute(
                "DELETE FROM choice_questions WHERE review_id = ? AND id NOT IN"
                " (SELECT id FROM choice_questions WHERE review_id = ?"
                " ORDER BY at DESC, id DESC LIMIT ?)",
                (review_id, review_id, QUESTIONS_KEPT),
            )
        return True

    def list(self, review_id: str) -> list[ChoiceQuestion]:
        """The review's questions, newest first."""
        rows = self._conn.execute(
            "SELECT body FROM choice_questions WHERE review_id = ? ORDER BY at DESC, id DESC",
            (review_id,),
        ).fetchall()
        return [ChoiceQuestion.model_validate_json(r["body"]) for r in rows]

    def by_review(self, review_ids: Collection[str]) -> dict[str, list[ChoiceQuestion]]:
        """Each given review's questions, newest first, in one query."""
        if not review_ids:
            return {}
        wanted = set(review_ids)
        rows = self._conn.execute(
            "SELECT review_id, body FROM choice_questions ORDER BY at DESC, id DESC"
        ).fetchall()
        out: dict[str, list[ChoiceQuestion]] = {}
        for r in rows:
            rid = r["review_id"]
            if rid in wanted:
                out.setdefault(rid, []).append(ChoiceQuestion.model_validate_json(r["body"]))
        return out
