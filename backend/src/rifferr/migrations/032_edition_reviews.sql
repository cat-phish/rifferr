-- F-EDITION-RENAMES: run albums with another copy in the library, waiting in the review queue
-- for Apply renames, Keep names or Fail album (EDITION-RENAMES-2). ``body`` is the whole
-- review as JSON: copies, comparison, prefilled suffixes and the library copies' pending
-- renames. ``claim`` is the job deciding or comparing it, so it is decided only once.
CREATE TABLE edition_reviews (
    id         TEXT PRIMARY KEY,
    profile    TEXT NOT NULL,
    run_id     TEXT NOT NULL,
    step_id    TEXT NOT NULL,
    album_id   TEXT NOT NULL,
    state      TEXT NOT NULL,
    body       TEXT NOT NULL,
    created_at TEXT NOT NULL,
    claim      TEXT
);
CREATE INDEX edition_reviews_run ON edition_reviews (run_id, state);
CREATE INDEX edition_reviews_pending ON edition_reviews (state, created_at);
