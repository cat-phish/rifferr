"""The latest AI safety review of each workflow (F-AI-SAFETY-REVIEW) in the app DB.
Moved out of ``appdb.py``."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from rifferr.appdb import AppDB


@dataclass(frozen=True)
class StoredWorkflowReview:
    """One row of ``workflow_ai_reviews`` (F-AI-SAFETY-REVIEW). ``review`` is the task's
    validated answer as JSON."""

    profile: str
    sha256: str
    workflow: str
    provider: str
    model: str
    review: dict[str, Any]
    rejections: list[str]
    created_at: str
    inputs_sha256: str = ""
    """Fingerprint of everything the review was sent (AI-SAFETY-REVIEW-14)."""


class AppWorkflowReviews:
    """The latest AI review of each workflow content hash, per profile. Unlike the AI
    cache it never expires or prunes (AI-SAFETY-REVIEW-6, -9); trust never reads it."""

    def __init__(self, db: AppDB) -> None:
        self.db = db

    @property
    def _conn(self) -> sqlite3.Connection:
        return self.db._conn  # pyright: ignore[reportPrivateUsage]

    def put(self, r: StoredWorkflowReview) -> None:
        self._conn.execute(
            "INSERT OR REPLACE INTO workflow_ai_reviews (profile, sha256, workflow, provider,"
            " model, review, rejections, created_at, inputs_sha256)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                r.profile,
                r.sha256,
                r.workflow,
                r.provider,
                r.model,
                json.dumps(r.review, ensure_ascii=False),
                json.dumps(r.rejections, ensure_ascii=False),
                r.created_at,
                r.inputs_sha256,
            ),
        )

    def get(self, profile: str, sha256: str) -> StoredWorkflowReview | None:
        row = self._conn.execute(
            "SELECT * FROM workflow_ai_reviews WHERE profile = ? AND sha256 = ?",
            (profile, sha256),
        ).fetchone()
        if row is None:
            return None
        return StoredWorkflowReview(
            profile=row["profile"],
            sha256=row["sha256"],
            workflow=row["workflow"],
            provider=row["provider"],
            model=row["model"],
            review=json.loads(row["review"]),
            rejections=json.loads(row["rejections"]),
            created_at=row["created_at"],
            inputs_sha256=row["inputs_sha256"],
        )
