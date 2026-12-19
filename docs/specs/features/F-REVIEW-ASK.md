# F-REVIEW-ASK: Ask a question on a choice review
Status: Implemented
Milestone: M5

## Context
B-232. Sometimes a reviewer needs an explanation before picking a choice, for example
"Is Bad Manners second or third wave ska?" on a genre review. Today the reviewer leaves
Rifferr to ask. C-AI-CORE (architecture §7) and F-AI-SUGGEST already provide the provider,
request preview, cache, and review context. This feature adds a single question and answer.

## Behavior
- REVIEW-ASK-1: A waiting choice review MUST offer "Ask a question" separately from
  "Ask AI" when the step has `with.ai` and AI is configured (AI-CORE-5). Hide it on
  steps without AI and on review gates, moves, and import decisions. Only an explicit
  question submission runs the task, with no confirmation for a single question. A
  question MUST contain non-whitespace text and be at most 500 characters. Group cards
  MUST show a question box per album row, sending only that album's context.
- REVIEW-ASK-2: Register the single-turn `review.ask` task via `rifferr.ai_tasks`
  (AI-CORE-8). Each request MUST send the submitted question and the same album context
  allowed by AI-SUGGEST-2, including the choice message, show values, rank_by values,
  offered option labels/descriptions/ranks, all rule labels, custom field names, guidance,
  configured context (including `tracks.*` in AI-SUGGEST-16), and remembered counts when
  applicable (CHOICE-MEMORY-8a). No earlier questions or answers are sent. Provider selection
  follows the review's AI configuration and AI-CORE-5/-7. The task's `sends` and the static
  safety report name the question and the same data sent by suggestions. The preview MUST
  show the exact request for the entered question without contacting the provider (AI-CORE-18).
- REVIEW-ASK-3: The task MUST return a schema-validated answer string, displayed as plain
  text. An answer MUST NOT modify choices, preselection, custom values, tags, or lane state,
  and MUST NOT expose a "Use" action. The reviewer can still use Ask AI and Custom as usual.
- REVIEW-ASK-4: Every successful answer MUST show input/output token usage and cost when
  known, marking estimated cost (AI-CORE-15/-23). Identical task inputs (question, album
  data, guidance, provider/model and prompt version as in AI-CORE-16) MUST use the existing
  cache. Mark a cache hit as cached with zero usage (AI-CORE-17). A changed input uses the
  normal cache key rules. No separate history is sent to the model.
- REVIEW-ASK-5: Store Q&As in the app DB with the individual choice review and restore them
  after reload, newest first. Retain only the latest 10 Q&As per review, discarding the
  oldest when another is stored. Remove its Q&As when the review is decided, skipped or rejected.
  A response completing after a review is resolved MUST NOT recreate Q&As or affect its lane.
  Other reviews remain usable while a question runs.
- REVIEW-ASK-6: A provider failure MUST show its redacted error under the question. The
  failure MUST NOT change any run, lane, choice or custom value. A failed request is never
  cached (AI-CORE-17). A request for a resolved review or one without `with.ai` MUST be
  refused before contacting a provider. The server resolves the input from the review and
  its profile, without accepting arbitrary album facts or provider credentials from the UI.

## Interfaces
- New task `review.ask` with the same review-context input as `choice.suggest`, plus
  `question: str`; output schema `{"answer": "<plain text>"}`. The answer grants no action.
- Proposed route `POST /api/choices/{id}/ask {question}` returns the stored Q&A or a
  redacted error. Preview uses `POST /api/ai/preview` with `task: review.ask` and
  `profile` and `input: {choice_id, question}`. The server MUST resolve the same waiting
  review context for preview and submission, checking that the review belongs to the
  requested profile. The queue and `GET /api/choices/{id}` include stored
  Q&As (empty when there are none), containing question, answer or error, time, provider,
  model, prompt version, usage and cached flag where applicable.

## Examples
On a genre-bucket review, the reviewer asks whether Bad Manners is second or third wave
ska. The answer explains its era, with token usage underneath. The current choice does
not change. Asking the identical question again with identical input gives a cached answer.
Reloading the card restores its Q&As. Skipping the album removes them.

## Extensibility
Use the existing AI task and provider registration, cache, preview, and usage accounting.
The later F-AI-CHAT can reuse the task; this feature has no conversation history.

## Security & safety
- Reuse the configured provider and existing timeout, retries and secret redaction from
  C-AI-CORE. All routes follow F-SECURITY, including JSON-only mutating endpoints.
- The task sends only its declared input; previews and the safety report expose the data
  sent to remote providers, including path warnings when configured.
- Render answers as text. No model tool calls, web lookup, or tag/file writes. Review
  decisions continue to go through the existing ChangeSet and journal path.
- Review-local Q&As are removed on resolution; the shared task cache retains its existing
  expiration and size policy (AI-CORE-17).

## Non-goals
- Follow-up conversation, history in the prompt, and the planned F-AI-CHAT panel.
- Converting an answer to a choice or custom value, or making AI decisions automatic.
- Questions on gates, move reviews or import decisions.

## Open questions
Resolved by the author, 2026-12-18: a question box per album row on group cards,
500 characters per question, and retain the latest 10 Q&As per review (REVIEW-ASK-1, -5).

## Tasks
- [x] Implement the registered task, validated text output and shared context/preview;
  test exactly what is sent, including track context, safety report and absence of history.
- [x] Implement waiting-review-only API and Q&A storage, cleanup on all decisions and
  stale-response protection; test cache hits, usage, redacted errors and reload.
- [x] Add the question UI with the agreed group placement and limits, test visibility,
  separate Ask AI and Custom controls, plain-text output and unchanged review/lane state.
- [x] Regenerate API schemas and TS client; Playwright test asking and deciding a review.
