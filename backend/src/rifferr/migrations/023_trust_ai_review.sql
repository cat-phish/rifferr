-- F-AI-SAFETY-REVIEW (AI-SAFETY-REVIEW-13): when the trusted content had an AI review, the
-- time of that review (workflow_ai_reviews.created_at); NULL when it had none. A record
-- only: no trust decision reads it (AI-SAFETY-REVIEW-8).
ALTER TABLE trusted_files ADD COLUMN ai_review_at TEXT;
