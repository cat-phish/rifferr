import { Text } from "@codemirror/state";
import { EditorView } from "@codemirror/view";
import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import type { ValidateResult, WorkflowDetail } from "../api/types";
import { diagnostics } from "../components/YamlEditor";
import { type Call, currentLocation, err, mockApi, renderApp } from "../test-utils";
import { nameProblem } from "./WorkflowsPage";

const PROFILES = [{ name: "main", backend: "beets", vars: [], secrets: [], error: null }];
const YAML = "# mine\nname: t\nsteps:\n  - {id: a, uses: test.echo}\n";
const SHA = "a".repeat(64);

function detail(over: Partial<WorkflowDetail> = {}): WorkflowDetail {
  return {
    name: "t",
    path: "/w/t.yaml",
    sha256: SHA,
    valid: true,
    trusted: true,
    yaml: YAML,
    errors: [],
    vars: [],
    missing_vars: [],
    called: [],
    steps: [],
    ...over,
  };
}

function result(over: Partial<ValidateResult> = {}): ValidateResult {
  return { valid: true, errors: [], safety: [], sha256: SHA, trusted: true, ...over };
}

// jsdom has no layout; CodeMirror measures text ranges.
const noRects = () => ({ length: 0, item: () => null, [Symbol.iterator]: [][Symbol.iterator] });
Range.prototype.getClientRects = noRects;
Range.prototype.getBoundingClientRect = () => new DOMRect();

beforeEach(() => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
});
afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

function setup(routes: Record<string, (call: Call) => unknown> = {}) {
  let current = detail();
  return mockApi({
    "GET /api/profiles": () => PROFILES,
    "GET /api/workflows": () => [
      { name: "t", path: "/w/t.yaml", valid: true, trusted: true, missing_vars: [] },
    ],
    "GET /api/workflows/t": () => current,
    "GET /api/workflows/fresh": () => err(404, "not_found"),
    "POST /api/workflows/check": () => result(),
    "POST /api/workflows/t/validate": () => result({ trusted: current.trusted }),
    "PUT /api/workflows/t": (call) => {
      const yaml = (call.body as { yaml: string }).yaml;
      current = detail({ yaml, sha256: "b".repeat(64), trusted: false });
      return result({ sha256: current.sha256, trusted: false });
    },
    "PUT /api/workflows/fresh": () => result({ trusted: false }),
    ...routes,
  });
}

function editor(): EditorView {
  const dom = screen.getByTestId("yaml-editor").querySelector(".cm-editor");
  const view = dom instanceof HTMLElement ? EditorView.findFromDOM(dom) : null;
  if (view === null) throw new Error("no editor");
  return view;
}

function type(text: string): void {
  const v = editor();
  act(() => {
    v.dispatch({ changes: { from: 0, to: v.state.doc.length, insert: text } });
  });
}

const checks = (calls: Call[]) => calls.filter((c) => c.path === "/api/workflows/check");

test("WORKFLOW_EDIT_1 loads the file text into the editor", async () => {
  setup();
  renderApp("/workflow-files/t/edit?profile=main");
  await screen.findByTestId("yaml-editor");
  await waitFor(() => {
    expect(editor().state.doc.toString()).toBe(YAML);
  });
});

test("WORKFLOW_EDIT_9 checks 400 ms after typing stops, with the newest text", async () => {
  const { calls } = setup();
  renderApp("/workflow-files/t/edit?profile=main");
  await screen.findByTestId("valid");
  const before = checks(calls).length;
  type(YAML + "#1\n");
  await act(async () => {
    await vi.advanceTimersByTimeAsync(200);
  });
  type(YAML + "#12\n");
  await act(async () => {
    await vi.advanceTimersByTimeAsync(300);
  });
  expect(checks(calls)).toHaveLength(before); // still typing
  await act(async () => {
    await vi.advanceTimersByTimeAsync(150);
  });
  await waitFor(() => {
    expect(checks(calls)).toHaveLength(before + 1);
  });
  expect(checks(calls).at(-1)?.body).toEqual({ name: "t", yaml: YAML + "#12\n" });
});

test("WORKFLOW_EDIT_10 errors become line markers; errors without a line only list", () => {
  const doc = Text.of(["name: t", "steps:", "  - id: a"]);
  const marks = diagnostics(doc, [
    { path: "steps[0]", message: "bad step", line: 3, column: 5 },
    { path: "", message: "no line", line: null, column: null },
    { path: "", message: "past the end", line: 9, column: 1 },
  ]);
  expect(marks).toHaveLength(1);
  expect(marks[0]).toMatchObject({ message: "bad step", severity: "error" });
  expect(marks[0]?.from).toBe(doc.line(3).from + 4);
  expect(marks[0]?.to).toBe(doc.line(3).to);
});

test("WORKFLOW_EDIT_10 WORKFLOW_EDIT_11 lists errors and the safety report for the text as typed", async () => {
  setup({
    "POST /api/workflows/check": () =>
      result({
        valid: false,
        errors: [{ path: "steps[0]", message: "unknown step type", line: 4, column: 5 }],
        safety: [{ step_id: "a", kind: "network", detail: "curl", workflow: null }],
      }),
  });
  renderApp("/workflow-files/t/edit?profile=main");
  const errors = await screen.findByTestId("errors");
  expect(errors).toHaveTextContent("4:5: steps[0]: unknown step type");
  expect(screen.getByTestId("safety")).toHaveTextContent("[a] network");
  expect(screen.getByTestId("valid")).toHaveTextContent("invalid");
});

test("WORKFLOW_EDIT_18 shows warnings for the text as typed", async () => {
  setup({
    "POST /api/workflows/check": () =>
      result({ warnings: ["step 's': 'genres:^$' matches the text '^$'"] }),
  });
  renderApp("/workflow-files/t/edit?profile=main");
  expect(await screen.findByTestId("workflow-warnings")).toHaveTextContent("genres:^$");
});

test("WORKFLOW_EDIT_2 _6 saves over the loaded hash and then offers trust", async () => {
  const { calls } = setup();
  renderApp("/workflow-files/t/edit?profile=main");
  await screen.findByTestId("valid");
  type(YAML + "# more\n");
  fireEvent.click(screen.getByTestId("save"));
  await waitFor(() => {
    expect(calls.some((c) => c.method === "PUT")).toBe(true);
  });
  expect(calls.find((c) => c.method === "PUT")?.body).toEqual({
    yaml: YAML + "# more\n",
    sha256: SHA,
  });
  const review = await screen.findByTestId("review");
  expect(within(review).getByRole("button", { name: /Trust this workflow/ })).toBeInTheDocument();
  expect(screen.getByText(/Saving never trusts a workflow/)).toBeInTheDocument();
});

test("WORKFLOW_EDIT_13 a conflict keeps the text and offers reload", async () => {
  setup({ "PUT /api/workflows/t": () => err(409, "hash_mismatch") });
  renderApp("/workflow-files/t/edit?profile=main");
  await screen.findByTestId("valid");
  type(YAML + "# mine\n");
  fireEvent.click(screen.getByTestId("save"));
  const conflict = await screen.findByTestId("conflict");
  expect(conflict).toHaveTextContent("changed on disk");
  expect(editor().state.doc.toString()).toBe(YAML + "# mine\n");
  fireEvent.click(within(conflict).getByRole("button", { name: "Reload" }));
  await waitFor(() => {
    expect(editor().state.doc.toString()).toBe(YAML);
  });
  expect(screen.queryByTestId("conflict")).not.toBeInTheDocument();
});

test("WORKFLOW_EDIT_12 leaving with unsaved edits asks first", async () => {
  setup();
  renderApp("/workflow-files/t/edit?profile=main");
  await screen.findByTestId("valid");
  type(YAML + "# unsaved\n");
  fireEvent.click(screen.getAllByRole("link", { name: "Workflow page" })[0] as HTMLElement);
  expect(await screen.findByText("Leave without saving?")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Stay" }));
  expect(currentLocation()).toMatch(/^\/workflow-files\/t\/edit/);
});

test("WORKFLOW_EDIT_14 the list links to the editor and New workflow opens a starter", async () => {
  let saved = false;
  const { calls } = setup({
    "GET /api/workflows/fresh": () =>
      saved ? detail({ name: "fresh", trusted: false }) : err(404, "not_found"),
    "POST /api/workflows/fresh/validate": () => result({ trusted: false }),
    "PUT /api/workflows/fresh": () => {
      saved = true;
      return result({ trusted: false });
    },
  });
  renderApp("/workflow-files?profile=main");
  const table = await screen.findByTestId("workflows");
  expect(within(table).getByRole("link", { name: "Edit" })).toHaveAttribute(
    "href",
    "/workflow-files/t/edit?profile=main",
  );
  fireEvent.click(screen.getByTestId("new-workflow"));
  const box = await screen.findByRole("textbox", { name: "File name" });
  fireEvent.change(box, { target: { value: "t" } });
  expect(screen.getByText("A workflow with this name already exists.")).toBeInTheDocument();
  fireEvent.change(box, { target: { value: "fresh" } });
  fireEvent.click(screen.getByRole("button", { name: "Open editor" }));
  await waitFor(() => {
    expect(currentLocation()).toBe("/workflow-files/fresh/edit?profile=main");
  });
  await screen.findByText(/New workflow fresh/);
  await waitFor(() => {
    expect(editor().state.doc.toString()).toContain("name: fresh");
  });
  fireEvent.click(screen.getByTestId("save"));
  await waitFor(() => {
    expect(calls.find((c) => c.method === "PUT")?.body).toMatchObject({ sha256: null });
  });
  // The first save of a new file offers trust (the e2e test covers the cached 404).
  expect(await screen.findByTestId("review")).toBeInTheDocument();
});

test("WORKFLOW_EDIT_3 new names follow the file-name rule", () => {
  expect(nameProblem("ok-name", [])).toBeNull();
  expect(nameProblem("../x", [])).not.toBeNull();
  expect(nameProblem(".hidden", [])).not.toBeNull();
  expect(nameProblem("a\\b", [])).not.toBeNull();
});

const HUB = {
  "GET /api/review": () => [],
  "GET /api/pipeline": () => ({ lanes: [], starting: [] }),
  "GET /api/profiles/main/inbox": () => [],
};

test("WORKFLOW_EDIT_16 the workflow page has an Edit tab with the editor", async () => {
  const { calls } = setup(HUB);
  renderApp("/workflows/t?profile=main");
  fireEvent.click(await screen.findByTestId("edit-tab"));
  await screen.findByTestId("valid");
  expect(currentLocation()).toMatch(/[?&]tab=edit/);
  expect(editor().state.doc.toString()).toBe(YAML);
  type(YAML + "# tab\n");
  fireEvent.click(screen.getByTestId("save"));
  await waitFor(() => {
    expect(calls.some((c) => c.method === "PUT" && c.path === "/api/workflows/t")).toBe(true);
  });
});

test("WORKFLOW_EDIT_17 switching tabs with unsaved edits asks first", async () => {
  setup(HUB);
  renderApp("/workflows/t?profile=main&tab=edit");
  await screen.findByTestId("valid");
  type(YAML + "# unsaved\n");
  fireEvent.click(screen.getByRole("tab", { name: "Runs" }));
  expect(await screen.findByText("Leave without saving?")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Stay" }));
  expect(currentLocation()).toMatch(/tab=edit/);
  expect(editor().state.doc.toString()).toContain("# unsaved");
  fireEvent.click(screen.getByRole("tab", { name: "Runs" }));
  fireEvent.click(await screen.findByRole("button", { name: "Leave" }));
  await waitFor(() => {
    expect(currentLocation()).toMatch(/tab=runs/);
  });
});
