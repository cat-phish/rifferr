"""The ``batch.*`` events of a batch job, on the profile's stream so ``/api/events``
carries them (F-BATCH-STEPS BATCH-STEPS-19). The Pipeline tab and the Review banner
update from them without polling."""

from __future__ import annotations

from collections.abc import Callable

from pydantic import JsonValue

from rifferr.appdb import AppDB, AppLanes
from rifferr.appdb_batch import AppParks
from rifferr.engine.batch import Parked
from rifferr.engine.batch_run import Chunk

Emit = Callable[[str, dict[str, JsonValue]], None]


class BatchEvents:
    def __init__(self, emit: Emit, db: AppDB, where: tuple[str, str, str, str]) -> None:
        self._emit, self._lanes, self._parks, self._where = emit, AppLanes(db), AppParks(db), where
        self._base: dict[str, JsonValue] = {
            "profile": where[0],
            "workflow": where[1],
            "step_id": where[2],
        }

    def started(self, chunk: Chunk, parked: list[Parked], size: int) -> None:
        """``batch.started`` with the first chunk of a batch."""
        if chunk.number == 1:
            chunks = -(-len(parked) // size)
            self._emit(
                "batch.started",
                {**self._base, "batch_id": chunk.id, "chunks": chunks, "albums": len(parked)},
            )

    def finished(self, chunk: Chunk, done: int) -> None:
        """``batch.chunk.finished`` with the albums whose lane failed; ``batch.finished``
        once no album is parked there any more. ``done`` counts earlier chunks' albums."""
        base: dict[str, JsonValue] = {**self._base, "batch_id": chunk.id}
        failed: list[JsonValue] = []
        for run_id, key in chunk.lanes:
            lane = self._lanes.load(run_id).get(key)
            if lane is not None and lane.state == "failed":
                failed.append(lane.label)
        self._emit("batch.chunk.finished", {**base, "chunk": chunk.number, "failed": failed})
        if not self._parks.parked(*self._where):
            self._emit("batch.finished", {**base, "albums": done + len(chunk.lanes)})
