-- F-UNDO-STEP (UNDO-STEP-6): every review decision as it is queued, so the header can
-- undo the latest ones. Reopening an album never deletes a row; `reopened_at` marks it.
CREATE TABLE decisions (
    id TEXT PRIMARY KEY,
    profile TEXT NOT NULL,
    kind TEXT NOT NULL,
    run_id TEXT NOT NULL,
    album_ids TEXT NOT NULL,
    step_id TEXT NOT NULL,
    label TEXT NOT NULL,
    decided_by TEXT,
    at TEXT NOT NULL,
    reopened_at TEXT
);
CREATE INDEX decisions_profile_at ON decisions (profile, at);
