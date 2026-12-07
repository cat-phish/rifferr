-- Composite indexes for hot API queries: filtered run events, profile job lookups, and lane state queries.
CREATE INDEX IF NOT EXISTS events_run_type_seq ON events (run_id, type, seq);
CREATE INDEX IF NOT EXISTS jobs_profile_state_kind ON jobs (profile, state, kind);
CREATE INDEX IF NOT EXISTS run_lanes_run_state ON run_lanes (run_id, state);
