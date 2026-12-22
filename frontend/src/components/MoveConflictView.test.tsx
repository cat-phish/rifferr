import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { expect, test } from "vitest";
import type { components } from "../api/schema";
import { type Call, err, mockApi, renderApp } from "../test-utils";

type S = components["schemas"];
const PROFILES = [{ name: "main", backend: "beets", vars: [], secrets: [], error: null }];
const T0 = "2026-11-18T12:00:00Z";
const RUN = "01BBBBBBBBBBBBBBBBBBBBBBBB";

function conflict(over: Partial<S["MoveConflict"]> = {}): S["MoveConflict"] {
  return {
    id: "m1",
    profile: "main",
    run_id: RUN,
    step_id: "into",
    album_id: "album:1",
    label: "The Beatles - Abbey Road",
    state: "pending",
    conflicts: ["/music/Beatles, The/(1969) Abbey Road [FLAC]/01. Come Together.flac exists"],
    src_dir: "/inbox/Abbey Road",
    dst_dir: "/music/Beatles, The/(1969) Abbey Road [FLAC]",
    settings: {
      mode: "move",
      formats: null,
      directory: "/music",
      artifacts: [],
      art_in_subfolders: false,
      stamp: null,
    },
    created_at: T0,
    attempts: 0,
    decided_by: null,
    decided_at: null,
    changeset_id: null,
    ...over,
  };
}

function setup(c: S["MoveConflict"], extra: Record<string, (call: Call) => unknown> = {}) {
  return mockApi({
    "GET /api/profiles": () => PROFILES,
    "GET /api/review": () => [
      {
        busy: false,
        kind: "move",
        id: c.id,
        profile: "main",
        run_id: RUN,
        workflow: "into-library",
        step_id: c.step_id,
        created_at: T0,
        move_conflict: c,
      } satisfies S["QueueItem"],
    ],
    "POST /api/move-conflicts/m1/decision": () => ({ job_id: "j1" }),
    ...extra,
  });
}

const bodies = (calls: Call[]) =>
  calls
    .filter((c) => c.method === "POST" && c.path === "/api/move-conflicts/m1/decision")
    .map((c) => c.body);

test("LIBRARY_MOVE_5a conflict lists folders and conflicts, then Retry", async () => {
  const { calls } = setup(conflict({ attempts: 2 }));
  renderApp("/review?profile=main");
  const card = await screen.findByTestId("queue-item");
  expect(within(card).getByText("Move conflict")).toBeInTheDocument();
  expect(within(card).getByTestId("move-folders")).toHaveTextContent(
    "/inbox/Abbey Road → /music/Beatles, The/(1969) Abbey Road [FLAC]",
  );
  expect(within(card).getByTestId("move-conflicts")).toHaveTextContent("Come Together.flac exists");
  expect(card).toHaveTextContent("Retried 2×, still conflicting.");
  fireEvent.click(within(card).getByRole("button", { name: "Retry" }));
  // Decided: the item leaves the waiting list at once (UI-REFRESH-20).
  await waitFor(() => {
    expect(card).not.toBeInTheDocument();
  });
  expect(bodies(calls)).toEqual([{ decision: "retry" }]);
});

test("LIBRARY_MOVE_5a Fail album, and errors show", async () => {
  const { calls } = setup(conflict({ src_dir: "", dst_dir: "" }), {
    "POST /api/move-conflicts/m1/decision": () => err(409, "busy", "a retry is running"),
  });
  renderApp("/review?profile=main");
  const card = await screen.findByTestId("move-conflict");
  expect(within(card).queryByTestId("move-folders")).toBeNull();
  fireEvent.click(within(card).getByRole("button", { name: "Fail album" }));
  expect(await within(card).findByText("a retry is running")).toBeInTheDocument();
  await waitFor(() => {
    expect(bodies(calls)).toEqual([{ decision: "fail" }]);
  });
});

const OFFER: S["MoveRenameOffer"] = {
  album: "Abbey Road",
  blocker: { album_id: "album:2", label: "The Beatles - Abbey Road", album: "Abbey Road" },
  blocker_reason: null,
};

test("EDITION_RENAMES_9 both rename actions are prefilled and retry with a rename", async () => {
  const { calls } = setup(conflict({ rename: OFFER }));
  renderApp("/review?profile=main");
  const card = await screen.findByTestId("move-conflict");
  const own = within(card).getByLabelText("This album's title");
  const other = within(card).getByLabelText(
    "Title of the album in the way (The Beatles - Abbey Road)",
  );
  expect(own).toHaveValue("Abbey Road");
  expect(other).toHaveValue("Abbey Road");
  fireEvent.change(other, { target: { value: "Abbey Road (Remaster) " } });
  fireEvent.click(
    within(card).getByRole("button", { name: "Rename the album in the way and retry" }),
  );
  await waitFor(() => {
    expect(bodies(calls)).toEqual([
      { decision: "retry", rename: { album_id: "album:2", album: "Abbey Road (Remaster)" } },
    ]);
  });
});

test("EDITION_RENAMES_9 this album's rename; blank titles can't be sent", async () => {
  const { calls } = setup(conflict({ rename: OFFER }));
  renderApp("/review?profile=main");
  const card = await screen.findByTestId("move-conflict");
  const own = within(card).getByLabelText("This album's title");
  const button = within(card).getByRole("button", { name: "Rename this album and retry" });
  fireEvent.change(own, { target: { value: "  " } });
  expect(button).toBeDisabled();
  fireEvent.change(own, { target: { value: "Abbey Road (Deluxe)" } });
  fireEvent.click(button);
  await waitFor(() => {
    expect(bodies(calls)).toEqual([
      { decision: "retry", rename: { album_id: "album:1", album: "Abbey Road (Deluxe)" } },
    ]);
  });
});

test("EDITION_RENAMES_9 an unavailable album in the way shows why", async () => {
  setup(
    conflict({
      rename: { album: "Abbey Road", blocker: null, blocker_reason: "no library album is in /x" },
    }),
  );
  renderApp("/review?profile=main");
  const card = await screen.findByTestId("move-conflict");
  expect(within(card).getByTestId("blocker-reason")).toHaveTextContent(
    "The album in the way can't be renamed here: no library album is in /x.",
  );
  expect(
    within(card).queryByRole("button", { name: "Rename the album in the way and retry" }),
  ).toBeNull();
  expect(within(card).getByRole("button", { name: "Rename this album and retry" })).toBeEnabled();
});

test("EDITION_RENAMES_9 an older card offers plain Retry and says how to get renames", async () => {
  setup(conflict());
  renderApp("/review?profile=main");
  const card = await screen.findByTestId("move-conflict");
  expect(within(card).queryByTestId("move-renames")).toBeNull();
  expect(within(card).getByTestId("no-rename-offer")).toHaveTextContent("Retry once to get them.");
  expect(within(card).getByRole("button", { name: "Retry" })).toBeEnabled();
});
