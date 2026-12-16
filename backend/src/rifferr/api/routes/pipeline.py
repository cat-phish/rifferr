"""Batch steps on the Pipeline page (F-BATCH-STEPS): Run now (BATCH-STEPS-10).

Run now queues a ``batch`` job for the albums parked at a step, whatever the start rule
says. With one already queued or running for those albums, it adds the albums parked now
to that job's ``run_now`` list instead, so their later chunks start too (-10, -11).
"""

from __future__ import annotations

from fastapi import APIRouter
from pydantic import Field, JsonValue

from rifferr.api.errors import ERROR_RESPONSES, ApiError, not_found
from rifferr.api.models import _Model  # pyright: ignore[reportPrivateUsage]
from rifferr.api.routes.workflows import get_profile, workflow_files
from rifferr.api.state import State
from rifferr.appdb_batch import AppParks
from rifferr.core.ids import new_ulid
from rifferr.core.workflow import load_workflow

router = APIRouter(prefix="/api/pipeline", tags=["pipeline"])


class BatchNowBody(_Model):
    profile: str = Field(max_length=200)
    workflow: str = Field(max_length=200, description="The workflow's `name:`")
    step_id: str = Field(max_length=200)


class BatchNowOut(_Model):
    job_id: str = Field(description="The `batch` job that runs the oldest albums")
    job_ids: list[str] = Field(
        description="One job per group of albums with the same resolved parameters "
        "(BATCH-STEPS-6); usually just `job_id`"
    )


@router.post(
    "/batch",
    status_code=202,
    response_model=BatchNowOut,
    responses={**ERROR_RESPONSES, 409: {"description": "Nothing is parked at the step"}},
)
async def run_batch_now(body: BatchNowBody, state: State) -> BatchNowOut:
    """Run now (BATCH-STEPS-10): queue a ``batch`` job for the albums parked at the step."""
    get_profile(state, body.profile)
    parks = AppParks(state.db)
    parked = parks.parked(body.profile, body.workflow, body.step_id)
    if not parked:
        if not _batch_step(state, body):
            raise not_found(f"batch step '{body.step_id}' in workflow '{body.workflow}'")
        raise ApiError(409, "nothing_parked", f"no albums wait at '{body.step_id}'")
    live = {
        (
            str(j.payload.get("workflow")),
            str(j.payload.get("step_id")),
            str(j.payload.get("params_hash")),
        ): j
        for j in [*state.db.jobs(body.profile, "queued"), *state.db.jobs(body.profile, "running")]
        if j.kind == "batch"
    }
    job_ids: list[str] = []
    for group in dict.fromkeys(p.params_hash for p in parked):
        covered: list[JsonValue] = [f"{p.run_id}/{p.key}" for p in parked if p.params_hash == group]
        running = live.get((body.workflow, body.step_id, group))
        if running is not None:  # -11: no second job; its later chunks take these too
            parks.cover(running.id, covered)
            job_ids.append(running.id)
            continue
        payload: dict[str, JsonValue] = {
            "workflow": body.workflow,
            "step_id": body.step_id,
            "params_hash": group,
            "batch_id": new_ulid(),
            "run_now": covered,
        }
        index = state.db.step_index(parked[0].run_id, body.step_id)  # BATCH-STEPS-17
        job_ids.append(state.db.submit_job(body.profile, "batch", payload, None, index).id)
    await state.supervisor.wake(body.profile)
    return BatchNowOut(job_id=job_ids[0], job_ids=job_ids)


def _batch_step(state: State, body: BatchNowBody) -> bool:
    """Whether a workflow of the profile named ``body.workflow`` has the batch step."""
    for paths in workflow_files(state, body.profile).values():
        for path in paths:
            try:
                workflow, _ = load_workflow(path.read_text(encoding="utf-8"), path.name)
            except Exception:  # a broken file has no batch step we could run
                continue
            if workflow.name == body.workflow and any(
                s.id == body.step_id and s.batch is not None for s in workflow.steps
            ):
                return True
    return False
