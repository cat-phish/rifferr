-- F-TRIGGERS (TRIGGERS-28): workflows whose triggers the user paused. A row means paused;
-- resuming deletes it. Manual runs are not affected.
CREATE TABLE paused_workflows (
    profile TEXT NOT NULL,
    workflow TEXT NOT NULL,
    paused_at TEXT NOT NULL,
    PRIMARY KEY (profile, workflow)
);
