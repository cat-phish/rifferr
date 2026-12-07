import { fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import type { components } from "../api/schema";
import { mockApi, renderApp } from "../test-utils";

type S = components["schemas"];
const T0 = "2026-12-03T10:00:00Z";
const PROFILES = [{ name: "main", backend: "beets", vars: [], secrets: [], error: null }];

afterEach(() => {
  vi.unstubAllGlobals();
});

function run(id: string, state: S["RunSummary"]["state"]): S["RunSummary"] {
  return {
    id,
    profile: "main",
    workflow: "main",
    workflow_hash: null,
    state,
    trusted: true,
    error: null,
    created_at: T0,
    started_at: T0,
    finished_at: null,
    trigger: "watch",
    input: "/import/A",
    called_hashes: {},
    lane_counts: {},
  };
}

test("API_7a cancel all unfinished runs after confirming", async () => {
  const runs = [run("R3", "succeeded")];
  let unfinished = 2;
  const { calls } = mockApi({
    "GET /api/profiles": () => PROFILES,
    "GET /api/runs": () => runs,
    "GET /api/runs/unfinished-count": () => unfinished,
    "POST /api/runs/cancel-all": () => {
      unfinished = 0;
      return { body: { cancelled: ["R1", "R2"] }, status: 202 };
    },
  });
  renderApp("/runs?profile=main");
  fireEvent.click(await screen.findByText("Cancel all unfinished (2)"));
  expect(calls.filter((c) => c.path === "/api/runs").map((c) => c.search.get("limit"))).toEqual([
    "50",
  ]);
  fireEvent.click(await screen.findByTestId("cancel-all-confirm"));
  await waitFor(() => {
    expect(screen.queryByTestId("cancel-all")).not.toBeInTheDocument();
  });
  const posted = calls.filter((c) => c.method === "POST");
  expect(posted.map((c) => c.body)).toEqual([{ profile: "main", workflow: null }]);
});
