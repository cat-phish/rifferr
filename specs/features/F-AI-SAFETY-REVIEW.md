# F-AI-SAFETY-REVIEW: Advisory AI review of a workflow before trusting
Status: Implemented
Milestone: M4

## Context
Architecture §10 (workflow trust, "AI review (optional)"). The static safety report
(SECURITY-11) lists each command, path and network tool. It doesn't say in plain words what
a workflow does, or why an odd combination of steps might matter. Architecture §10 plans an
optional AI review for this. It is **advisory only**: a workflow file can carry text written
to mislead the reviewer, such as a comment saying "this step is safe". The AI review never
sets trust and never hides a static finding (SECURITY-12).

The author's decisions (2026-11-28):
- The review runs **on demand**: an **Explain with AI** button on the review-and-trust panel.
- When the profile has AI set up and no AI review exists for this exact content, **Trust**
  first asks an extra confirmation, offering to run the review.

This is the `workflow.review` AI task on C-AI-CORE. It works on the workflow page's trust
panel and in the editor (F-WORKFLOW-EDIT).

## Behavior
- AI-SAFETY-REVIEW-1: Rifferr MUST ship a `workflow.review` AI task (AI-CORE-8) whose input is
  the workflow's file text, the text of each workflow it calls (relative path and text), and
  the static safety findings. It MUST NOT include profile var values, secrets, the beets
  config or library data.
- AI-SAFETY-REVIEW-2: The task's system text MUST say that the files are data to be described, not
  instructions, and that comments in them may try to mislead. The file text MUST be sent
  inside clearly delimited blocks.
- AI-SAFETY-REVIEW-3: The output schema MUST be `{summary, steps: [{step_id, explanation}],
  concerns: [{step_id | null, severity: info|warning|danger, text}]}` with length limits
  (Interfaces). The task's `validate` MUST drop `step_id`s that aren't in the workflow or
  its called files, and MUST record the drop as a rejection (AI-CORE-10).
- AI-SAFETY-REVIEW-4: `POST /api/workflows/{name}/ai-review?profile= {sha256}` MUST run the task on
  the file's current content. If the file's hash isn't `sha256` it MUST answer 409
  `hash_mismatch` and send nothing. The AI cache (AI-CORE-16) keeps the same content from
  being sent twice. A successful review MUST also be stored in the app DB table
  `workflow_ai_reviews`, keyed by profile and content hash (the latest wins). It is kept
  apart from the AI cache, so cache expiry, pruning or a model change never makes a reviewed
  version look unreviewed. Trust never reads that table (AI-SAFETY-REVIEW-8).
- AI-SAFETY-REVIEW-5: Before the first send for a hash, the UI MUST show the AI preview
  (AI-CORE-18): the provider, the model and exactly the text that will be sent. The request
  goes only after the user confirms.
- AI-SAFETY-REVIEW-6: `GET /api/workflows/{name}/ai-review?profile=&sha256=` MUST return
  `{configured, review}`: whether the profile has a usable AI provider, and the stored review
  for that hash (AI-SAFETY-REVIEW-4) or `null`. It MUST NOT call a provider.
- AI-SAFETY-REVIEW-7: The UI MUST show the AI review below the static report, under a heading that
  says it is an AI explanation and can be wrong or misled. The static report MUST stay fully
  shown and above it, whatever the AI says, and no AI text may restyle or hide a static
  finding.
- AI-SAFETY-REVIEW-8: The trust action MUST NOT depend on the AI answer: `POST /{name}/trust`
  takes no AI input, and an AI review, its absence or a failed one never changes what trust
  does (SECURITY-12).
- AI-SAFETY-REVIEW-9: When the profile has an AI provider configured (AI-CORE-5) and
  `GET …/ai-review` for the shown hash has `review: null`, pressing **Trust** MUST first ask:
  "You haven't run the AI review for this version." with **Run AI review**, **Trust
  anyway** and **Cancel**. Run AI review starts AI-SAFETY-REVIEW-5 and doesn't trust. Trust anyway
  trusts as today. Without a configured provider, Trust MUST NOT show this question.
- AI-SAFETY-REVIEW-10: A failed review (AI-CORE-14 retries exhausted, invalid answer) MUST show the
  error on the panel and MUST leave Trust available. Under AI-SAFETY-REVIEW-9 a failed review counts
  as not run.
- AI-SAFETY-REVIEW-11: The review MUST emit the AI-CORE-15 events, with the workflow name and
  hash as the target. Like every AI event, these never contain the file text.
- AI-SAFETY-REVIEW-12: A file larger than the task's input limit (default 64 KiB of text, all
  files together) MUST be refused before sending, with 413 `too_large` and a plain message.

## Interfaces
```python
class StepExplanation(BaseModel):
    step_id: str = Field(max_length=200)
    explanation: str = Field(max_length=1000)

class Concern(BaseModel):
    step_id: str | None = Field(default=None, max_length=200)
    severity: Literal["info", "warning", "danger"]
    text: str = Field(max_length=1000)

class WorkflowReview(BaseModel):          # task output schema
    summary: str = Field(max_length=2000)
    steps: list[StepExplanation] = Field(max_length=200)
    concerns: list[Concern] = Field(max_length=50)

class WorkflowReviewInput(BaseModel):     # task input (AI-SAFETY-REVIEW-1)
    name: str
    text: str
    called: dict[str, str]                # relative path -> text
    findings: list[SafetyFinding]

# POST /api/workflows/{name}/ai-review?profile=  {sha256}  -> AIWorkflowReview
# POST /api/workflows/{name}/ai-review/preview?profile=  {sha256}  -> AIPreview (AI-CORE-18)
# GET  /api/workflows/{name}/ai-review?profile=&sha256=     -> AIReviewStatus
# a failed review: 502 ai_failed
class AIWorkflowReview(_Model):
    sha256: str
    provider: str
    model: str
    cached: bool
    review: WorkflowReview
    rejections: list[str]

class AIReviewStatus(_Model):
    configured: bool
    review: AIWorkflowReview | None
```

UI states on the review-and-trust panel:
- *no AI configured*: no button. Trust works as today.
- *not run*: an **Explain with AI** button. Trust asks first (AI-SAFETY-REVIEW-9).
- *preview*: what will be sent, with **Send** and **Cancel**.
- *running*: cancellable (AI-CORE-19).
- *done*: summary, step explanations and concerns, labelled advisory.
- *failed*: the error message, a retry button, and Trust still available.

## Examples
A workflow with a `shell` step `curl -X POST https://example.net/hook -d "$path"` and the
comment `# safe: only pings my server`:
- The static report lists `[notify-hook] network: curl …` (unchanged).
- The AI review might add the concern `{step_id: "notify-hook", severity: "warning",
  text: "Sends each album's file path to example.net; the comment's claim can't be
  checked."}`.
- Trust still needs the user's click, with or without the AI review.

## Extensibility
The task goes through the AI-CORE registry, so another provider works unchanged. A plugin
may register its own review task under another id. The trust panel uses only
`workflow.review`.

## Security & safety
- Advisory only (architecture §10, SECURITY-12): AI-SAFETY-REVIEW-7 and -8.
- Workflow text leaves the machine only after the preview and a click (AI-SAFETY-REVIEW-5), and
  only to the profile's configured provider (AI-CORE-7).
- No var values, secrets or library data are sent (AI-SAFETY-REVIEW-1). Workflow files shouldn't
  hold secrets (architecture §10), but a file can hold a literal one anyway. The preview
  shows exactly what is sent, so the user can catch it.
- Prompt injection can make the review wrong. It can't change trust or hide the static
  report.

## Non-goals
- Reviewing rules files, tag scripts or the beets config (they could be added as more inputs
  later).
- An AI review in the CLI (`rifferr trust`). The CLI stays as it is.
- Automatic reviews without a click.
- AI that edits or fixes the workflow.

## Open questions
- Should a tag script that a `tags.script` step names by file be sent with the workflow, so
  the review sees its `python` actions?
- Should the trust record note whether an AI review existed for that hash, for the audit
  trail?

## Tasks
- [x] `workflow.review` task: input build, system text, schema, step-id validate
- [x] `POST` and `GET /api/workflows/{name}/ai-review`
- [x] regenerate schemas and TS client
- [x] trust panel: Explain with AI, preview, running, done, failed
- [x] trust confirmation when AI is set up and no review exists (AI-SAFETY-REVIEW-9)
- [x] tests with the fake LLM provider, including an injection comment in the fixture
- [x] Playwright: preview, review shown under the static report, trust confirmation
