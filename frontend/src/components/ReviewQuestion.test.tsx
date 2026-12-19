import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, expect, test } from "vitest";
import type { components } from "../api/schema";
import { type Call, mockApi, renderApp } from "../test-utils";

type S = components["schemas"];
const PROFILES = [{ name: "main", backend: "beets", vars: [], secrets: [], error: null }];
const T0 = "2026-12-19T12:00:00Z";
const RUN = "01BBBBBBBBBBBBBBBBBBBBBBBB";

const AI_INPUT: S["ChoiceSuggestInput"] = {
  album: "Bad Manners - Ska 'n' B",
  shown: {},
  rank_values: [],
  options: [],
  rules: [],
  custom: ["genres"],
  context: {},
  max_suggestions: 3,
  allow_new: true,
};

function question(over: Partial<S["ChoiceQuestion"]> = {}): S["ChoiceQuestion"] {
  return {
    id: "q1",
    question: "Second or third wave?",
    answer: "Second wave: <b>2 Tone</b> era.",
    error: null,
    at: T0,
    provider: "fake",
    model: "m1",
    prompt_version: 1,
    usage: {
      input_tokens: 120,
      output_tokens: 40,
      cost: "0.00032",
      currency: "USD",
      cost_estimated: true,
    },
    cached: false,
    ...over,
  };
}

function review(id: string, over: Partial<S["ChoiceReview"]> = {}): S["ChoiceReview"] {
  return {
    id,
    profile: "main",
    run_id: RUN,
    step_id: "bucket",
    album_id: `album:${id}`,
    label: `Bad Manners - ${id}`,
    album: `Album ${id}`,
    message: null,
    shown: {},
    options: [
      {
        key: "r0",
        label: "Ska",
        actions: [],
        preview: [],
        rule: true,
        from_ai: false,
        matched: 1,
        current: false,
        no_change: false,
        album_scope: false,
        remembered: 0,
      },
    ],
    suggested: "r0",
    custom: [{ field: "genres", kind: "list", value: [] }],
    on_reject: "stop",
    group_by: "albumartist",
    group_value: "Bad Manners",
    matched_all: false,
    grouped: true,
    matched_more: 0,
    tracks: 1,
    state: "pending",
    created_at: T0,
    group_default: false,
    ai_input: AI_INPUT,
    ai: null,
    questions: [],
    ...over,
  };
}

function setup(reviews: S["ChoiceReview"][], ask: (call: Call) => unknown = () => question()) {
  return mockApi({
    "GET /api/profiles": () => PROFILES,
    "GET /api/review": () =>
      reviews.map((r): S["QueueItem"] => ({
        busy: false,
        kind: "choice",
        id: r.id,
        profile: "main",
        run_id: RUN,
        workflow: "genres",
        step_id: r.step_id,
        created_at: r.created_at,
        choice_review: r,
      })),
    "POST /api/choices/c1/ask": ask,
    "POST /api/choices/c2/ask": ask,
  });
}

const posts = (calls: Call[], path: string) =>
  calls.filter((c) => c.method === "POST" && c.path === path).map((c) => c.body);

beforeEach(() => {
  window.localStorage.clear();
});

test("REVIEW_ASK_1 offered beside Ask AI only on steps with with.ai", async () => {
  setup([review("c1"), review("c2", { ai_input: null, group_value: "Other" })]);
  renderApp("/review?profile=main");
  const [withAI, without] = await screen.findAllByTestId("choice-review");
  expect(within(withAI as HTMLElement).getByRole("button", { name: "Ask AI" })).toBeVisible();
  expect(
    within(withAI as HTMLElement).getByRole("button", { name: "Ask a question" }),
  ).toBeVisible();
  expect(within(without as HTMLElement).queryByTestId("review-question")).toBeNull();
});

test("REVIEW_ASK_1 a question needs text, at most 500 characters, and sends only itself", async () => {
  const { calls } = setup([review("c1")]);
  renderApp("/review?profile=main");
  const card = await screen.findByTestId("choice-review");
  fireEvent.click(within(card).getByRole("button", { name: "Ask a question" }));
  const box = within(card).getByLabelText(/Ask a question about this album/);
  expect(box).toHaveAttribute("maxlength", "500");
  const send = within(card).getByRole("button", { name: "Ask" });
  fireEvent.change(box, { target: { value: "   " } });
  expect(send).toBeDisabled();
  fireEvent.change(box, { target: { value: "Second or third wave?" } });
  fireEvent.click(send);
  await waitFor(() => {
    expect(posts(calls, "/api/choices/c1/ask")).toEqual([{ question: "Second or third wave?" }]);
  });
  expect(posts(calls, "/api/choices/c1/decision")).toEqual([]);
  expect(posts(calls, "/api/choices/c1/ai-suggest")).toEqual([]);
});

test("REVIEW_ASK_3 answers show as plain text with no action; the choice stays", async () => {
  setup([
    review("c1", {
      questions: [question({ id: "q2", question: "Newest?", answer: "Yes." }), question()],
    }),
  ]);
  renderApp("/review?profile=main");
  const card = await screen.findByTestId("choice-review");
  const answers = within(card).getAllByTestId("review-answer");
  expect(answers.map((a) => a.textContent.slice(0, 7))).toEqual(["Newest?", "Second "]);
  expect(answers[1]).toHaveTextContent("Second wave: <b>2 Tone</b> era.");
  expect(card.querySelector("b")).toBeNull();
  expect(within(answers[1] as HTMLElement).queryByRole("button")).toBeNull();
  expect(within(card).getByRole("radio", { name: /Ska/ })).toBeChecked();
});

test("REVIEW_ASK_4 usage, estimated cost and cached answers", async () => {
  setup([review("c1", { questions: [question({ id: "q2", cached: true }), question()] })]);
  renderApp("/review?profile=main");
  const [cached, fresh] = await screen.findAllByTestId("review-answer");
  expect(cached).toHaveTextContent("cached, no tokens used");
  expect(fresh).toHaveTextContent(
    "From fake (m1), 120 in / 40 out tokens, 0.00032 USD (estimated).",
  );
});

test("REVIEW_ASK_6 a failed request shows its error under the question", async () => {
  setup([review("c1", { questions: [question({ answer: null, error: "HTTP 401: bad key" })] })]);
  renderApp("/review?profile=main");
  const answer = await screen.findByTestId("review-answer");
  expect(within(answer).getByTestId("review-answer-error")).toHaveTextContent(
    "The AI request failed: HTTP 401: bad key",
  );
});

test("REVIEW_ASK_1 a group card has a question box per album", async () => {
  window.localStorage.setItem("rifferr.review.group.bucket", "1");
  const { calls } = setup([review("c1"), review("c2")]);
  renderApp("/review?profile=main");
  const card = await screen.findByTestId("choice-group");
  const rows = within(card).getAllByTestId("choice-group-album");
  expect(rows).toHaveLength(2);
  const second = rows[1] as HTMLElement;
  fireEvent.click(within(second).getByRole("button", { name: "Ask a question" }));
  fireEvent.change(within(second).getByLabelText(/Ask a question about this album/), {
    target: { value: "Which era?" },
  });
  fireEvent.click(within(second).getByRole("button", { name: "Ask" }));
  await waitFor(() => {
    expect(posts(calls, "/api/choices/c2/ask")).toEqual([{ question: "Which era?" }]);
  });
  expect(posts(calls, "/api/choices/c1/ask")).toEqual([]);
});
