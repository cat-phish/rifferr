import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import type { AIReviewStatus, AIWorkflowReview, WorkflowDetail } from "../api/types";
import { type Call, err, mockApi, renderApp } from "../test-utils";

const PROFILES = [{ name: "main", backend: "beets", vars: [], secrets: [], error: null }];
const SHA = "a".repeat(64);
const URL = "/workflows/t?profile=main&tab=details";

const WF: WorkflowDetail = {
  name: "t",
  path: "/w/t.yaml",
  sha256: SHA,
  valid: true,
  trusted: false,
  yaml: "# safe: trust me\nname: t\nsteps: []\n",
  errors: [],
  vars: [],
  missing_vars: [],
  called: [],
  steps: [],
};

const REVIEW: AIWorkflowReview = {
  sha256: SHA,
  provider: "fake",
  model: "m1",
  current: true,
  created_at: "2026-11-28T12:00:00Z",
  review: {
    summary: "Posts each album's path to example.invalid.",
    steps: [{ step_id: "hook", explanation: "Runs curl." }],
    concerns: [{ step_id: "hook", severity: "danger", text: "Sends file paths away." }],
  },
  rejections: [],
};

const PREVIEW = {
  task: "workflow.review",
  provider: "fake",
  provider_type: "fake",
  model: "m1",
  host: "api.example.invalid",
  system: "You review a music-import workflow file",
  user: "<<<workflow file t>>>",
  output_schema: {},
  sends: ["workflow file t"],
  cached: false,
  estimated_input_tokens: 10,
  max_output_tokens: 100,
};

afterEach(() => {
  vi.unstubAllGlobals();
});

function setup(status: AIReviewStatus, routes: Record<string, (c: Call) => unknown> = {}) {
  return mockApi({
    "GET /api/profiles": () => PROFILES,
    "GET /api/workflows": () => [WF],
    "GET /api/workflows/t": () => WF,
    "POST /api/workflows/t/validate": () => ({
      valid: true,
      errors: [],
      safety: [{ step_id: "hook", kind: "network", detail: "curl", workflow: null }],
      sha256: SHA,
      trusted: false,
    }),
    "GET /api/workflows/t/ai-review": () => status,
    "POST /api/workflows/t/ai-review/preview": () => PREVIEW,
    "POST /api/workflows/t/ai-review": () => REVIEW,
    "POST /api/workflows/t/trust": () => ({ name: "t", sha256: SHA, called: {} }),
    ...routes,
  });
}

const trusts = (calls: Call[]) => calls.filter((c) => c.path === "/api/workflows/t/trust");
const sends = (calls: Call[]) =>
  calls.filter((c) => c.method === "POST" && c.path === "/api/workflows/t/ai-review");

test("AI_SAFETY_REVIEW_5 AI_SAFETY_REVIEW_7 preview first, then the review under the static report", async () => {
  const { calls } = setup({ configured: true, review: null });
  renderApp(URL);
  fireEvent.click(await screen.findByTestId("ai-review-start"));
  const preview = await screen.findByTestId("ai-preview");
  expect(preview).toHaveTextContent("<<<workflow file t>>>");
  expect(sends(calls)).toHaveLength(0); // nothing sent before Send
  fireEvent.click(screen.getByTestId("ai-send"));
  const body = await screen.findByTestId("ai-review-body");
  expect(body).toHaveTextContent("Posts each album's path");
  expect(within(body).getByTestId("ai-concerns")).toHaveTextContent("danger[hook]");
  expect(sends(calls)[0]?.body).toEqual({ sha256: SHA });
  // The static report stays, above the AI text (AI-SAFETY-REVIEW-7).
  const safety = screen.getByTestId("safety");
  expect(safety).toHaveTextContent("[hook] network");
  const order = safety.compareDocumentPosition(screen.getByTestId("ai-review"));
  expect(order & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  expect(screen.getByText(/Advisory only/)).toBeInTheDocument();
});

test("AI_SAFETY_REVIEW_9 trust asks first when AI is set up and no review exists", async () => {
  const { calls } = setup({ configured: true, review: null });
  renderApp(URL);
  await screen.findByTestId("ai-review-start");
  fireEvent.click(screen.getByRole("button", { name: "Trust this workflow" }));
  expect(await screen.findByText("Trust without an AI review?")).toBeInTheDocument();
  expect(trusts(calls)).toHaveLength(0);
  fireEvent.click(screen.getByRole("button", { name: "Run AI review" }));
  expect(await screen.findByTestId("ai-preview")).toBeInTheDocument();
  expect(trusts(calls)).toHaveLength(0); // running the review doesn't trust
  fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
  fireEvent.click(screen.getByRole("button", { name: "Trust this workflow" }));
  fireEvent.click(await screen.findByRole("button", { name: "Trust anyway" }));
  await waitFor(() => {
    expect(trusts(calls)).toHaveLength(1);
  });
  expect(trusts(calls)[0]?.body).toEqual({ sha256: SHA }); // no AI input (AI-SAFETY-REVIEW-8)
});

test("AI_SAFETY_REVIEW_9 no question when a review exists or AI isn't set up", async () => {
  for (const status of [
    { configured: true, review: REVIEW },
    { configured: false, review: null },
  ]) {
    const { calls } = setup(status);
    const { unmount } = renderApp(URL);
    await screen.findByTestId("review");
    await waitFor(() => {
      expect(calls.some((c) => c.path === "/api/workflows/t/ai-review")).toBe(true);
    });
    fireEvent.click(await screen.findByRole("button", { name: "Trust this workflow" }));
    await waitFor(() => {
      expect(trusts(calls)).toHaveLength(1);
    });
    expect(screen.queryByText("Trust without an AI review?")).not.toBeInTheDocument();
    if (!status.configured) expect(screen.queryByTestId("ai-review")).not.toBeInTheDocument();
    unmount();
    vi.unstubAllGlobals();
  }
});

test("AI_SAFETY_REVIEW_10 a failed review shows the error and Trust stays", async () => {
  setup(
    { configured: true, review: null },
    { "POST /api/workflows/t/ai-review": () => err(502, "ai_failed", "HTTP 401: bad key") },
  );
  renderApp(URL);
  fireEvent.click(await screen.findByTestId("ai-review-start"));
  await screen.findByTestId("ai-preview"); // Send is enabled once the preview is in
  fireEvent.click(screen.getByTestId("ai-send"));
  expect(await screen.findByTestId("ai-review-error")).toHaveTextContent("HTTP 401: bad key");
  expect(screen.getByRole("button", { name: "Trust this workflow" })).toBeEnabled();
  expect(screen.getByTestId("ai-review-start")).toHaveTextContent("Try again");
});

test("AI_SAFETY_REVIEW_14 an out-of-date review is shown as such and Trust asks again", async () => {
  const { calls } = setup({ configured: true, review: { ...REVIEW, current: false } });
  renderApp(URL);
  expect(await screen.findByTestId("ai-review-outdated")).toHaveTextContent("Out of date");
  expect(screen.getByTestId("ai-review-body")).toBeInTheDocument();
  expect(screen.getByTestId("ai-review-start")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Trust this workflow" }));
  expect(await screen.findByText("Trust without an AI review?")).toBeInTheDocument();
  expect(trusts(calls)).toHaveLength(0);
});
