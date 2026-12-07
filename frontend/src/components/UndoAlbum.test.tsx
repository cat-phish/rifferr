import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { RouterProvider, createMemoryRouter } from "react-router";
import { expect, test } from "vitest";
import { useAppEvents } from "../hooks/useReviewQueue";
import { Providers, newQueryClient } from "../providers";
import { FakeEventSource, mockApi, renderApp } from "../test-utils";
import { BulkUndoMenu, UndoAlbumMenu } from "./UndoAlbum";

const PROFILES = [{ name: "main", error: null, beets: null }];
const REOPEN = "/api/runs/r1/lanes/a1/reopen";

function AppEvents() {
  useAppEvents();
  return null;
}

function menu() {
  const router = createMemoryRouter(
    [{ path: "*", element: <UndoAlbumMenu runId="r1" album="a1" label="X - One" /> }],
    { initialEntries: ["/?profile=main"] },
  );
  render(
    <Providers client={newQueryClient()} env="test">
      <AppEvents />
      <RouterProvider router={router} />
    </Providers>,
  );
}

test("UNDO_STEP_4_and_5 undo from here lists steps, start over first, and reopens", async () => {
  const { calls } = mockApi({
    [`GET ${REOPEN}`]: () => ({
      steps: [
        { id: "kind", start_over: true },
        { id: "year", start_over: false },
      ],
      problem: null,
    }),
    [`POST ${REOPEN}`]: () => ({ status: 202, body: { job_id: "j1" } }),
  });
  menu();
  fireEvent.click(screen.getByTestId("undo-album"));
  expect(await screen.findByText("Start this album over")).toBeTruthy();
  fireEvent.click(screen.getByTestId("undo-from-year"));
  fireEvent.click(await screen.findByTestId("undo-album-confirm"));
  await waitFor(() => {
    expect(calls.filter((c) => c.method === "POST").map((c) => c.body)).toEqual([
      { to_step: "year", workflow: "stored" },
    ]);
  });
});

test("UNDO_STEP_2 the menu says why the album can't be reopened now", async () => {
  mockApi({
    [`GET ${REOPEN}`]: () => ({
      steps: [{ id: "kind", start_over: true }],
      problem: "the run is running; wait until it pauses or finishes",
    }),
  });
  menu();
  fireEvent.click(screen.getByTestId("undo-album"));
  expect((await screen.findByTestId("undo-album-problem")).textContent).toContain("running");
});

test("UNDO_STEP_7 header undoes the latest undoable decision", async () => {
  const { calls } = mockApi({
    "GET /api/profiles": () => PROFILES,
    "GET /api/decisions": () => [
      {
        id: "d2",
        ids: ["d2"],
        kind: "import",
        step_id: "import",
        label: "Import: apply",
        albums: [],
        by: "ui",
        at: "2026-12-04T10:01:00Z",
        undoable: false,
        why: "an import: use Undo this run",
      },
      {
        id: "d1",
        ids: ["d1", "d0"],
        kind: "choice",
        step_id: "kind",
        label: "Collaboration",
        albums: ["X - One", "X - Two"],
        by: "ui",
        at: "2026-12-04T10:00:00Z",
        undoable: true,
        why: null,
      },
    ],
    "POST /api/decisions/undo": () => ({ status: 202, body: { jobs: ["j1", "j2"], failed: [] } }),
  });
  renderApp("/settings?profile=main");
  const button = await screen.findByTestId("undo-last");
  await waitFor(() => {
    expect(button.textContent).toContain("Undo Collaboration");
  });
  fireEvent.click(button);
  await waitFor(() => {
    expect(calls.filter((c) => c.path === "/api/decisions/undo").map((c) => c.body)).toEqual([
      { ids: ["d1", "d0"] },
    ]);
  });
});

test("UNDO_STEP_12 bulk menu (UNDO_STEP_11) offers common steps and lists albums not sent back", async () => {
  const { calls } = mockApi({
    "POST /api/reopen/check": () => ({
      steps: ["kind", "genre"],
      blocked: [{ run_id: "r1", album_id: "a3", label: "C", reason: "the run is running" }],
    }),
    "POST /api/reopen": () => ({
      status: 202,
      body: {
        jobs: ["j1"],
        skipped: [{ run_id: "r1", album_id: "a2", label: "B", reason: "changed state" }],
      },
    }),
  });
  const router = createMemoryRouter(
    [
      {
        path: "*",
        element: (
          <BulkUndoMenu
            albums={["A", "B", "C"].map((l, n) => ({
              run_id: "r1",
              album_id: `a${String(n + 1)}`,
              label: l,
            }))}
          />
        ),
      },
    ],
    { initialEntries: ["/?profile=main"] },
  );
  render(
    <Providers client={newQueryClient()} env="test">
      <RouterProvider router={router} />
    </Providers>,
  );
  fireEvent.click(screen.getByTestId("undo-bulk"));
  expect((await screen.findByTestId("undo-bulk-blocked")).textContent).toContain("1 can't go back");
  expect(screen.getByTestId("undo-bulk-start-over").textContent).toBe("Start these 2 albums over");
  fireEvent.click(screen.getByTestId("undo-bulk-from-genre"));
  fireEvent.click(await screen.findByTestId("undo-bulk-confirm"));
  expect((await screen.findByTestId("undo-bulk-skipped")).textContent).toContain(
    "B: changed state",
  );
  expect(calls.find((c) => c.path === "/api/reopen")?.body).toMatchObject({
    start_over: false,
    to_step: "genre",
  });
});

test("UNDO_STEP_15 the header button shows, disabled, before any decision", async () => {
  mockApi({ "GET /api/profiles": () => PROFILES, "GET /api/decisions": () => [] });
  renderApp("/settings?profile=main");
  const button = await screen.findByTestId("undo-last");
  await waitFor(() => {
    expect(button.textContent).toContain("Nothing to undo yet");
  });
  expect(button).toBeDisabled();
});

test("UNDO_STEP_16 the confirm dialog names the steps undo can't revert", async () => {
  mockApi({
    [`GET ${REOPEN}`]: () => ({
      steps: [
        { id: "kind", start_over: true, not_undone: ["featured-artists", "replaygain"] },
        { id: "genre", start_over: false, not_undone: ["replaygain"] },
        { id: "final", start_over: false, not_undone: [] },
      ],
      problem: null,
    }),
  });
  menu();
  fireEvent.click(screen.getByTestId("undo-album"));
  fireEvent.click(await screen.findByTestId("undo-from-genre"));
  expect((await screen.findByTestId("undo-not-undone")).textContent).toContain(
    "Not undone, and run again: replaygain.",
  );
});

test("UNDO_STEP_17 a changed workflow file is used by default, unless the step can't", async () => {
  const { calls } = mockApi({
    [`GET ${REOPEN}`]: () => ({
      steps: [
        { id: "kind", start_over: true, current_problem: null },
        { id: "year", start_over: false, current_problem: "the current workflow has no step year" },
      ],
      problem: null,
      workflow_changed: true,
    }),
    [`POST ${REOPEN}`]: () => ({ status: 202, body: { job_id: "j1" } }),
  });
  menu();
  fireEvent.click(screen.getByTestId("undo-album"));
  fireEvent.click(await screen.findByTestId("undo-from-year"));
  const box = await screen.findByTestId<HTMLInputElement>("undo-current-workflow");
  expect(box.checked).toBe(false);
  expect(box.disabled).toBe(true);
  expect(screen.getByText(/no step year/)).toBeTruthy();
  fireEvent.click(screen.getByTestId("undo-album-confirm"));
  await waitFor(() => {
    expect(calls.filter((c) => c.method === "POST").at(-1)?.body).toEqual({
      to_step: "year",
      workflow: "stored",
    });
  });
  fireEvent.click(screen.getByTestId("undo-album"));
  fireEvent.click(await screen.findByTestId("undo-start-over"));
  expect((await screen.findByTestId<HTMLInputElement>("undo-current-workflow")).checked).toBe(true);
  fireEvent.click(screen.getByTestId("undo-album-confirm"));
  await waitFor(() => {
    expect(calls.filter((c) => c.method === "POST").at(-1)?.body).toEqual({
      to_step: "kind",
      workflow: "current",
    });
  });
});

test("UNDO_STEP_3 a send-back stopped by changed files is reported and can go back anyway", async () => {
  const { calls } = mockApi({
    "POST /api/reopen/check": () => ({ steps: ["kind"], blocked: [] }),
    "POST /api/reopen": (call) => ({
      status: 202,
      body: {
        jobs: (call.body as { force: string[] }).force.length > 0 ? ["j3"] : ["j1", "j2"],
        skipped: [],
      },
    }),
  });
  const router = createMemoryRouter(
    [
      {
        path: "*",
        element: (
          <BulkUndoMenu
            albums={["A", "B"].map((l, n) => ({
              run_id: "r1",
              album_id: `a${String(n + 1)}`,
              label: l,
            }))}
          />
        ),
      },
    ],
    { initialEntries: ["/?profile=main"] },
  );
  render(
    <Providers client={newQueryClient()} env="test">
      <AppEvents />
      <RouterProvider router={router} />
    </Providers>,
  );
  fireEvent.click(screen.getByTestId("undo-bulk"));
  fireEvent.click(await screen.findByTestId("undo-bulk-start-over"));
  fireEvent.click(await screen.findByTestId("undo-bulk-confirm"));
  expect((await screen.findByTestId("undo-sending")).textContent).toContain("0 of 2 done");
  const events = FakeEventSource.last("/api/events");
  act(() => {
    events.emit("job.finished", { data: { job_id: "j1", state: "succeeded" } });
    events.emit("job.finished", {
      data: {
        job_id: "j2",
        state: "failed",
        error: "undo stopped at journal entry e1",
        result: { changed_files: ["/m/B/1.flac", "/m/B/2.flac"] },
      },
    });
  });
  expect((await screen.findByTestId("undo-failed")).textContent).toContain(
    "B: 2 files changed since they were moved",
  );
  fireEvent.click(screen.getByTestId("undo-force"));
  await waitFor(() => {
    expect(calls.filter((c) => c.path === "/api/reopen").at(-1)?.body).toMatchObject({
      albums: [{ run_id: "r1", album_id: "a2" }],
      start_over: true,
      force: ["/m/B/1.flac", "/m/B/2.flac"],
    });
  });
  expect((await screen.findByTestId("undo-sending")).textContent).toContain("1 of 2 done");
  act(() => {
    events.emit("job.finished", { data: { job_id: "j3", state: "succeeded" } });
  });
  await waitFor(() => {
    expect(screen.queryByTestId("undo-bulk-confirm")).toBeNull();
  });
});

test("UNDO_STEP_3 one album's stopped send-back can go back anyway", async () => {
  const { calls } = mockApi({
    [`GET ${REOPEN}`]: () => ({ steps: [{ id: "kind", start_over: true }], problem: null }),
    [`POST ${REOPEN}`]: () => ({ status: 202, body: { job_id: "j1" } }),
  });
  menu();
  fireEvent.click(screen.getByTestId("undo-album"));
  fireEvent.click(await screen.findByTestId("undo-start-over"));
  fireEvent.click(await screen.findByTestId("undo-album-confirm"));
  await screen.findByTestId("undo-sending");
  act(() => {
    FakeEventSource.last("/api/events").emit("job.finished", {
      data: { job_id: "j1", state: "failed", result: { changed_files: ["/m/1.mp3"] } },
    });
  });
  fireEvent.click(await screen.findByTestId("undo-force"));
  await waitFor(() => {
    expect(calls.filter((c) => c.method === "POST").at(-1)?.body).toEqual({
      to_step: "kind",
      workflow: "stored",
      force: ["/m/1.mp3"],
    });
  });
});
