-- F-BATCH-STEPS BATCH-STEPS-17: run jobs are claimed by the index of their next step,
-- earliest first. step_order is the run's step ids after calls are expanded (set when
-- the worker starts the run); next_step_index is set each time the run job is queued.
ALTER TABLE jobs ADD COLUMN next_step_index INTEGER NOT NULL DEFAULT 0;
ALTER TABLE jobs ADD COLUMN step_order TEXT;
