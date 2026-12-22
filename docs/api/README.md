# API Documentation

Human-readable guide to the HTTP API, organized by area so you only need to read
the spec for the area you are changing. Exact request and response shapes are in
[`schemas/openapi.json`](../../schemas/openapi.json). That file is generated: do
not edit it by hand. After changing a model or route, run `pnpm gen:api` in
`frontend/` to regenerate it and the TypeScript client. The specs below describe
intent, permissions, rules and error behavior.

## Conventions
- Base path: `/api`. Outside it: `/healthz`, `/auth/*`, `/hooks/{profile}/{name}` (webhooks) and `/openapi.json`.
- Auth: a session cookie or `Authorization: Bearer <token>`. Host, Origin and JSON-only checks are always on, even with `--no-auth`. See [F-SECURITY](../specs/features/F-SECURITY.md).
- Errors: every error is `{"error": {"code", "message", "details"?}}` with a stable `code` string, for example `404 not_found` or `409 hash_mismatch`. See API-11 in [F-API](../specs/features/F-API.md).
- Progress is sent over SSE (`GET /api/events`, `GET /api/runs/{id}/events`). Clients do not poll.

## Areas

Route code is in `backend/src/rifferr/api/routes/`.

| Route file | Spec | Covers |
|---|---|---|
| `profiles.py`, `workflows.py`, `runs.py` | [F-API](../specs/features/F-API.md) | Profiles, workflow files and trust, runs and events |
| `scripts.py` | [S-TAGSCRIPT](../specs/steps/S-TAGSCRIPT.md) | Tag script files |
| `review.py` | [F-REVIEW-QUEUE](../specs/features/F-REVIEW-QUEUE.md) | Review queue and decisions. A move conflict (`GET /api/move-conflicts/{id}`) has `rename`: the run album's current `album` title, and `blocker` (`album_id`, `label`, `album`) or `blocker_reason`; it is `null` on conflicts stored before [F-EDITION-RENAMES](../specs/features/F-EDITION-RENAMES.md). `POST /api/move-conflicts/{id}/decision` accepts `{"decision": "retry", "rename": {"album_id": "...", "album": "New title"}}`. A rename with `fail` or a blank title returns 400, and an album the card doesn't offer returns 409 `not_offered`. |
| `editions.py` | [F-EDITION-RENAMES](../specs/features/F-EDITION-RENAMES.md) | Edition reviews of a run's albums. `GET /api/editions/{id}` returns the review with `search_link_groups` (the profile's `artist` and `release` lists) and `search_albums` (each copy's search name), filled when served; the queue lists it as kind `edition`. `POST /api/editions/{id}/decision {decision: apply|keep|fail, suffixes?}` and `POST /api/editions/{id}/compare {source: rules|ai}` queue a job (202). After Apply renames, the named `library.move` FileChangeSet carries `edition_renames`: each copy's old and new title and folder and its `problems`; any problem makes accepting it fail with the reasons. A review carries `kept`: the suffixes Keep both saved per copy, which fill `suffixes` over the prefill. With Keep both, `POST /api/imports/{id}/decision` keeps an empty suffix; when the run's stored workflow has a later run-scoped `library.editions` step, the import decision stores the ones that differ from the card's suggestion as `suffixes` (keyed by album id) instead of proposing renames (EDITION-RENAMES-4). |
| `library.py` | [F-LIBRARY-HUB](../specs/features/F-LIBRARY-HUB.md), [F-TAG-GRID](../specs/features/F-TAG-GRID.md), [F-FIELD-SUGGEST](../specs/features/F-FIELD-SUGGEST.md) | Library browsing and edits. [F-ALBUM-EDIT](../specs/features/F-ALBUM-EDIT.md) adds `GET /api/profiles/{profile}/library/fields` with `query` and `scope`. It returns populated names mapped to text, list, number or boolean across all matches. `POST /api/profiles/{profile}/library/bulk-edit` accepts 1–50 distinct fields across a `set` map of literal strings or lists and a `delete` list. Overlap returns 422. Protected fields return 409. Success returns 202 with one run ID for the selection and optional move. `GET /api/profiles/{profile}/library/values` takes `field`, `scope` (`album` or `item`), optional `q` (case-insensitive substring) and `limit` (1–20, default 20). It returns matching labels in `rule_values` and distinct library entries in `values`, most frequent first with alphabetical ties. The limit applies only to library entries. |
| `covers.py` | [F-COVER-PICKER](../specs/features/F-COVER-PICKER.md) | Cover search and selection. The profile cover view includes the extension map. Local cover changes can carry the selected basename in `art_source`, checked against the album folder and image hash. Stored cover reviews include local images with their `filtered` reason (`small` or `aspect`). A person can choose a listed image regardless of automatic adoption names and filters. |
| `audio.py` | [F-REVIEW-AUDIO](../specs/features/F-REVIEW-AUDIO.md) | A library item's audio for the review card player (`GET /api/items/{item_id}/audio`, HTTP Range) |
| `pipeline.py` | [F-UI-REFRESH](../specs/features/F-UI-REFRESH.md), [F-BATCH-STEPS](../specs/features/F-BATCH-STEPS.md) | `GET /api/pipeline`: every live album and its step, failed albums, and batch steps with parked albums (`batches[]`: counts, the running chunk, `blocked_by`, `starts_at`). Run now for a batch step: queue a `batch` job for the albums parked there (`POST /api/pipeline/batch`, 202; 404 unknown step; 409 nothing parked) |
| `ai.py` | [F-AI-SUGGEST](../specs/features/F-AI-SUGGEST.md) | AI suggestions |
| `review_ask.py` | [F-REVIEW-ASK](../specs/features/F-REVIEW-ASK.md) | One question about a waiting choice review's album: `POST /api/choices/{id}/ask {question}` (1–500 characters, not blank) returns the stored Q&A, with `answer` or the redacted `error`, provider, model, usage and `cached`. 404 unknown review; 409 `already_resolved` (also when it was decided while the question ran: nothing is stored); 400 `no_ai` (step without `with.ai`) or `invalid_input`; 503 `ai_unavailable`. All refusals happen before any provider is contacted. The preview is `POST /api/ai/preview` with `task: review.ask`, `profile` and `input: {choice_id, question}`; the server builds the album data from the review. Choice reviews (queue and `GET /api/choices/{id}`) carry `questions`, newest first, at most 10; they are deleted when the review is decided, skipped, rejected or cancelled |
| `triggers.py`, `hooks.py` | [F-TRIGGERS](../specs/features/F-TRIGGERS.md) | Folder watch, schedule and webhook triggers |
| `dashboard.py` | [F-DASHBOARD](../specs/features/F-DASHBOARD.md) | Dashboard data |
| `settings.py`, `rules.py` | [F-SETTINGS](../specs/features/F-SETTINGS.md) | Settings and rules files |
| `undo.py` | [C-JOURNAL](../specs/core/C-JOURNAL.md), [F-UNDO-STEP](../specs/features/F-UNDO-STEP.md) | Undo |
