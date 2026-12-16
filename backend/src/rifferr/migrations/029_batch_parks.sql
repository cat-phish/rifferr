-- F-BATCH-STEPS: where each lane parked at a batch step belongs (BATCH-STEPS-6, -7).
-- One row per parked lane: the step's with:/when: as its run resolved them, and when it
-- parked. A row whose lane no longer waits at the step is stale and ignored; parking the
-- lane again replaces it.
CREATE TABLE batch_parks (
    run_id      TEXT NOT NULL,
    key         TEXT NOT NULL,
    profile     TEXT NOT NULL,
    workflow    TEXT NOT NULL,
    step_id     TEXT NOT NULL,
    params_hash TEXT NOT NULL,
    params      TEXT NOT NULL,
    query       TEXT NOT NULL,
    parked_at   TEXT NOT NULL,
    PRIMARY KEY (run_id, key)
);

CREATE INDEX batch_parks_group ON batch_parks (profile, workflow, step_id, params_hash, parked_at);
