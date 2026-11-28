-- F-AI-SAFETY-REVIEW: the latest advisory AI review of each workflow content hash, per
-- profile. Kept apart from ai_cache, which expires and prunes answers: a version that was
-- reviewed stays reviewed (AI-SAFETY-REVIEW-6, -9). Never read by trust (AI-SAFETY-REVIEW-8).
CREATE TABLE workflow_ai_reviews (
    profile     TEXT NOT NULL,
    sha256      TEXT NOT NULL,
    workflow    TEXT NOT NULL,
    provider    TEXT NOT NULL,
    model       TEXT NOT NULL,
    review      TEXT NOT NULL,
    rejections  TEXT NOT NULL,
    created_at  TEXT NOT NULL,
    PRIMARY KEY (profile, sha256)
);
