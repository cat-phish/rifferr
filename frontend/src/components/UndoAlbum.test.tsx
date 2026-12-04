import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { RouterProvider, createMemoryRouter } from "react-router";
import { expect, test } from "vitest";
import { Providers, newQueryClient } from "../providers";
import { mockApi, renderApp } from "../test-utils";
import { UndoAlbumMenu } from "./UndoAlbum";

const PROFILES = [{ name: "main", error: null, beets: null }];
const REOPEN = "/api/runs/r1/lanes/a1/reopen";

function menu() {
  const router = createMemoryRouter(
    [{ path: "*", element: <UndoAlbumMenu runId="r1" album="a1" label="X - One" /> }],
    { initialEntries: ["/?profile=main"] },
  );
  render(
    <Providers client={newQueryClient()} env="test">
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
      { to_step: "year" },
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
  expect(button.textContent).toContain("Undo Collaboration");
  fireEvent.click(button);
  await waitFor(() => {
    expect(calls.filter((c) => c.path === "/api/decisions/undo").map((c) => c.body)).toEqual([
      { ids: ["d1", "d0"] },
    ]);
  });
});
