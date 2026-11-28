-- F-AI-SAFETY-REVIEW (AI-SAFETY-REVIEW-14): a fingerprint of everything the review was sent
-- (the workflow, the files it calls, the tag-script files it names). A review whose inputs
-- changed since is out of date. Rows from before this column have '' and so are out of date.
ALTER TABLE workflow_ai_reviews ADD COLUMN inputs_sha256 TEXT NOT NULL DEFAULT '';
