import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { expect, test } from "vitest";
import type { components } from "../api/schema";
import { type Call, mockApi, renderApp } from "../test-utils";

type S = components["schemas"];

const PROFILES = [{ name: "main", backend: "beets", vars: [], secrets: [], error: null }];
const T0 = "2026-12-21T12:00:00Z";

function review(): S["EditionReview"] {
  const copy = (id: string, label: string, title: string) => ({
    copy: id,
    label,
    fields: { albumartist: "Jeff Buckley", album: title, year: 1994 },
  });
  return {
    id: "e1",
    profile: "main",
    run_id: "R1",
    step_id: "editions",
    album_id: "a1",
    label: "Jeff Buckley - Grace",
    copies: [
      copy("a1", "Jeff Buckley - Grace", "Grace"),
      copy("a2", "Jeff Buckley - Grace", "Grace"),
    ],
    verdict: {
      copies: [
        { copy: "a1", suffix: " (Legacy)", distinguishing: [], shared: [], notes: [] },
        { copy: "a2", suffix: null, distinguishing: [], shared: [], notes: [] },
      ],
      sure: false,
      reason: "No signal tells them apart.",
      ai_available: true,
    },
    suffixes: { a1: " (Legacy)", a2: "" },
    possible_duplicate: false,
    move_with: "final-move",
    rules: "rules/editions.yaml",
    state: "pending",
    created_at: T0,
    search_link_groups: [
      { name: "release", links: [{ name: "Discogs", url: "https://d.example/s?q={query}" }] },
    ],
    search_albums: { a1: "Grace", a2: "Grace" },
  };
}

function queueItem(): S["QueueItem"] {
  return {
    busy: false,
    kind: "edition",
    id: "e1",
    profile: "main",
    run_id: "R1",
    workflow: "w",
    step_id: "editions",
    created_at: T0,
    state: null,
    edition_review: review(),
  };
}

test("EDITION_RENAMES_3 the card reuses the Edition panel with prefills and search links", async () => {
  mockApi({ "GET /api/profiles": () => PROFILES, "GET /api/review": () => [queueItem()] });
  renderApp("/review?profile=main");
  const card = await screen.findByTestId("edition-review");
  const panel = within(card).getByTestId("edition-panel");
  expect(
    within(panel).getByLabelText("Title suffix for Jeff Buckley - Grace (this run)"),
  ).toHaveValue(" (Legacy)");
  expect(
    within(panel).getByLabelText("Title suffix for Jeff Buckley - Grace (in the library)"),
  ).toHaveValue("");
  const links = within(panel).getAllByRole("link", { name: /Discogs/ });
  expect(links[0]).toHaveAttribute("href", "https://d.example/s?q=Jeff%20Buckley%20Grace");
  expect(card).toHaveTextContent(
    "Library copies are retitled and moved when you accept step final-move.",
  );
});

test("EDITION_RENAMES_5 Apply renames sends every suffix box", async () => {
  const { calls } = mockApi({
    "GET /api/profiles": () => PROFILES,
    "GET /api/review": () => [queueItem()],
    "POST /api/editions/e1/decision": () => ({ job_id: "j1" }),
  });
  renderApp("/review?profile=main");
  const card = await screen.findByTestId("edition-review");
  fireEvent.change(
    within(card).getByLabelText("Title suffix for Jeff Buckley - Grace (in the library)"),
    {
      target: { value: " (1994)" },
    },
  );
  fireEvent.click(within(card).getByRole("button", { name: "Apply renames" }));
  await waitFor(() => {
    expect(calls.some((c: Call) => c.path === "/api/editions/e1/decision")).toBe(true);
  });
  const sent = calls.find((c: Call) => c.path === "/api/editions/e1/decision");
  expect(sent?.body).toEqual({ decision: "apply", suffixes: { a1: " (Legacy)", a2: " (1994)" } });
});

test("EDITION_RENAMES_3 Compare again and Ask AI post to the review's compare route", async () => {
  const { calls } = mockApi({
    "GET /api/profiles": () => PROFILES,
    "GET /api/review": () => [queueItem()],
    "POST /api/editions/e1/compare": () => ({ job_id: "j2" }),
  });
  renderApp("/review?profile=main");
  const card = await screen.findByTestId("edition-review");
  fireEvent.click(within(card).getByRole("button", { name: "Ask AI" }));
  await waitFor(() => {
    expect(calls.find((c: Call) => c.path === "/api/editions/e1/compare")?.body).toEqual({
      source: "ai",
    });
  });
});
