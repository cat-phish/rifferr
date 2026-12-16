"""API models of the Pipeline page: retrying failed albums (F-LANE-RETRY) and batch steps
(F-BATCH-STEPS). Moved out of ``models.py``."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class BatchChunk(_Model):
    n: int
    of: int = Field(description="Chunks in the batch, counting the albums still parked")


class PipelineBatch(_Model):
    """A batch step with parked albums (F-BATCH-STEPS BATCH-STEPS-18)."""

    workflow: str
    step_id: str
    albums: int
    runs: int
    idle_after: str
    running: bool
    chunk: BatchChunk | None = Field(default=None, description="The chunk running now")
    blocked_by: Literal["jobs_queued", "review_active", "none"] = Field(
        description="Why the batch hasn't started: other jobs go first, or a person is"
        " reviewing and something changed less than idle_after ago"
    )
    starts_at: datetime | None = Field(
        default=None, description="With review_active: when it starts if nothing changes"
    )


class PipelineRetryBody(_Model):
    """Retry every retryable failed album at one step (LANE-RETRY-8)."""

    profile: str = Field(max_length=200)
    workflow: str = Field(max_length=200)
    step_id: str = Field(max_length=200)
    workflow_text: Literal["stored", "current"] = "stored"
    note: str | None = Field(default=None, max_length=2000)


class RetrySkipped(_Model):
    run_id: str
    album: str
    label: str
    reason: str


class PipelineRetried(_Model):
    runs: list[str] = Field(description="Runs queued again")
    albums: list[str] = Field(description="Albums retried")
    skipped: list[RetrySkipped]
