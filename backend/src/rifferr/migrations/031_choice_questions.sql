-- F-REVIEW-ASK: questions a reviewer asked about the album of a waiting choice review, with
-- the AI's answer or error (REVIEW-ASK-5). ``body`` is the whole Q&A as JSON. Only the
-- newest 10 per review are kept.
CREATE TABLE choice_questions (
    id        TEXT PRIMARY KEY,
    review_id TEXT NOT NULL,
    body      TEXT NOT NULL,
    at        TEXT NOT NULL
);
CREATE INDEX choice_questions_review ON choice_questions (review_id, at);

-- A review that stops waiting (chosen, skipped, rejected or cancelled) loses its questions,
-- whichever code path resolved it.
CREATE TRIGGER choice_questions_resolved
AFTER UPDATE OF state ON choice_reviews
WHEN NEW.state != 'pending'
BEGIN
    DELETE FROM choice_questions WHERE review_id = NEW.id;
END;
