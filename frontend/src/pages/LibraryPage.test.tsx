import { act, cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, expect, test } from "vitest";
import type { components } from "../api/schema";
import { DEFAULT_COLUMNS } from "../lib/grid";
import { type Call, FakeEventSource, mockApi, renderApp } from "../test-utils";

type S = components["schemas"];
const STREAM = "/api/profiles/main/events";

function profiles(
  grid: S["GridColumns"] = { album: null, item: null },
  letterBar?: S["LetterBar"],
): S["ProfileSummary"][] {
  return [
    {
      name: "main",
      backend: "beets",
      vars: [],
      secrets: [],
      error: null,
      grid_columns: grid,
      ...(letterBar ? { letter_bar: letterBar } : {}),
    },
  ];
}

function page(year = 2001, over: Partial<S["AlbumSnapshot"]["fields"]> = {}): S["LibraryPage"] {
  return {
    albums: [
      {
        id: "a1",
        path: "/m/Band/Live",
        fields: { albumartist: "Band", album: "Live", year, genres: ["Rock"], ...over },
        items: [
          { id: "i1", path: "/m/1.flac", fields: { track: 1, title: "One", artist: "Band" } },
          { id: "i2", path: "/m/2.flac", fields: { track: 2, title: "Two", artist: "Band" } },
        ],
      },
      {
        id: "a2",
        path: "/m/Band/Other",
        fields: { albumartist: "Band", album: "Other", year: 1999 },
        items: [{ id: "i3", path: "/m/3.flac", fields: { track: 1, title: "Three" } }],
      },
    ],
    album_fields: ["album", "albumartist", "genres", "year"],
    item_fields: ["artist", "title", "track"],
    truncated: false,
    matched: 2,
    offset: 0,
  };
}

interface Opts {
  library?: (call: Call) => unknown;
  check?: (call: Call) => unknown;
  changes?: (call: Call) => unknown;
  recent?: () => unknown;
  grid?: S["GridColumns"];
  letterBar?: S["LetterBar"];
  stats?: () => unknown;
  config?: () => unknown;
  promoteTargets?: () => unknown;
}

function defaultStats(): S["LibraryStats"] {
  return {
    albums: 2,
    items: 3,
    artists: 1,
    total_length: 3660,
    formats: [{ format: "FLAC", albums: 2, items: 3 }],
    recent: [
      {
        id: "album-1",
        albumartist: "Band",
        album: "Live",
        year: 2001,
        format: "FLAC",
        added: 1700000000,
        has_art: true,
        item_count: 2,
      },
    ],
    attention: { missing_art: 1, missing_year: 0, missing_genre: 1 },
    plugins: ["rifferr", "missing"],
    db_initialized: true,
  };
}

function defaultConfig(): S["LibraryConfigOut"] {
  return {
    saved_queries: [],
    library_commands: [],
    commands_sha256: "",
    commands_trusted: true,
    protect_fields: [],
  };
}

function setup(o: Opts = {}) {
  return mockApi({
    "GET /api/profiles": () => profiles(o.grid, o.letterBar),
    "GET /api/profiles/main/library": o.library ?? (() => page()),
    "GET /api/profiles/main/library/stats": o.stats ?? (() => defaultStats()),
    "GET /api/profiles/main/library/config": o.config ?? (() => defaultConfig()),
    "GET /api/profiles/main/library/promote-targets": o.promoteTargets ?? (() => []),
    "PUT /api/profiles/main/library/saved-queries": (call) =>
      (call.body as { saved_queries: unknown[] }).saved_queries,
    "POST /api/profiles/main/changes/check":
      o.check ??
      ((call) => ({ problems: [], targets: (call.body as { targets: unknown[] }).targets })),
    "POST /api/profiles/main/changes":
      o.changes ??
      (() => ({ status: 202, body: { changesets: ["cs1"], job_id: "j1", queued_behind: [] } })),
    "GET /api/profiles/main/changes": o.recent ?? (() => []),
    "POST /api/profiles/main/journal/e1/undo": () => ({ status: 202, body: { job_id: "j2" } }),
  });
}

beforeEach(() => {
  window.localStorage.clear();
});

const rowOf = (key: string) =>
  screen.getAllByTestId("grid-row").find((r) => r.dataset.row === key) as HTMLElement;
const cellOf = (key: string, field: string) =>
  within(rowOf(key))
    .getAllByTestId("cell")
    .find((c) => c.dataset.field === field) as HTMLElement;
const calls = (all: Call[], method: string, path: string) =>
  all.filter((c) => c.method === method && c.path === path);

async function editCell(key: string, field: string, value: string) {
  fireEvent.doubleClick(cellOf(key, field));
  const input = await screen.findByLabelText(`${field} value`, { selector: "input" });
  fireEvent.change(input, { target: { value } });
  fireEvent.keyDown(input, { key: "Enter" });
}

async function emit(type: string, data: Record<string, unknown>, seq: number) {
  await act(async () => {
    FakeEventSource.last(STREAM).emit(type, { seq, type, run_id: "profile:main", data }, seq);
    await Promise.resolve();
  });
}

test("TAG_GRID_1 library page: query, scope, grid and nav", async () => {
  const { calls: all } = setup();
  renderApp("/library?profile=main&tab=browse");
  expect(await screen.findByRole("link", { name: "Library" })).toBeInTheDocument();
  await waitFor(() => {
    expect(screen.getAllByTestId("grid-row")).toHaveLength(2);
  });
  expect(screen.getByRole("link", { name: "beets query" })).toHaveAttribute(
    "href",
    "https://beets.readthedocs.io/en/stable/reference/query.html",
  );
  expect(cellOf("album:a1", "album")).toHaveTextContent("Live");
  fireEvent.change(screen.getByLabelText("Query"), { target: { value: "year:2001" } });
  await waitFor(() => {
    expect(calls(all, "GET", "/api/profiles/main/library").at(-1)?.search.get("query")).toBe(
      "year:2001",
    );
  });
  fireEvent.click(screen.getByText("Items"));
  await waitFor(() => {
    expect(calls(all, "GET", "/api/profiles/main/library").at(-1)?.search.get("scope")).toBe(
      "item",
    );
  });
  await waitFor(() => {
    expect(screen.getAllByTestId("grid-row")).toHaveLength(3);
  });
  expect(cellOf("item:i1", "title")).toHaveTextContent("One");
});

test("TAG_GRID_3 default columns: built-in, profile, remembered choice", async () => {
  setup({ grid: { album: ["album", "year"], item: null } });
  renderApp("/library?profile=main&tab=browse");
  await waitFor(() => {
    expect(screen.getAllByTestId("grid-row")).toHaveLength(2);
  });
  const headers = () =>
    within(screen.getByTestId("tag-grid"))
      .getAllByRole("columnheader")
      .map((h) => h.textContent);
  expect(headers()).toEqual(["album", "year"]);
  const stored = JSON.parse(window.localStorage.getItem("rifferr.grid.main.item") ?? "{}") as {
    columns: string[];
  };
  expect(stored.columns).toEqual(DEFAULT_COLUMNS.item);
  // A choice made in the UI wins over the profile default next time.
  cleanup();
  window.localStorage.setItem(
    "rifferr.grid.main.album",
    JSON.stringify({ columns: ["albumartist"], widths: { albumartist: 222 } }),
  );
  renderApp("/library?profile=main&tab=browse");
  await waitFor(() => {
    expect(screen.getAllByTestId("grid-row")).toHaveLength(2);
  });
  expect(headers()).toEqual(["albumartist"]);
  expect(cellOf("album:a1", "albumartist")).toHaveStyle({ width: "222px" });
});

test("TAG_GRID_4 FIELD_SUGGEST_5 expanded tracks request item values and allow free entry on lookup failure", async () => {
  const { calls: all } = setup();
  renderApp("/library?profile=main&tab=browse");
  await waitFor(() => {
    expect(screen.getAllByTestId("grid-row")).toHaveLength(2);
  });
  fireEvent.click(within(rowOf("album:a1")).getByRole("button", { name: "Expand" }));
  await waitFor(() => {
    expect(screen.getAllByTestId("grid-row")).toHaveLength(4);
  });
  expect(cellOf("item:i2", "title")).toHaveTextContent("Two");
  fireEvent.doubleClick(cellOf("item:i2", "title"));
  const title = await screen.findByRole("combobox", { name: "title value" });
  fireEvent.focus(title);
  fireEvent.change(title, { target: { value: "Deux" } });
  await waitFor(() => {
    const lookup = calls(all, "GET", "/api/profiles/main/library/values").at(-1);
    expect(Object.fromEntries(lookup?.search ?? [])).toMatchObject({
      scope: "item",
      field: "title",
      q: "Deux",
    });
  });
  fireEvent.keyDown(title, { key: "Enter" });
  expect(cellOf("item:i2", "title")).toHaveAttribute("data-pending", "true");
});

test("TAG_GRID_3 column width previews a drag and saves on release", async () => {
  setup({ grid: { album: ["album", "year"], item: null } });
  renderApp("/library?profile=main&tab=browse");
  const handle = await screen.findByTestId("resize-album");
  const column = screen.getByRole("columnheader", { name: "album" });
  const width = Number.parseInt(column.style.width, 10);
  const storage = () => window.localStorage.getItem("rifferr.grid.main.album");
  await waitFor(() => {
    expect(storage()).not.toBeNull();
  });
  const before = storage();
  const pointer = (type: string, x: number) =>
    fireEvent(handle, new MouseEvent(type, { bubbles: true, clientX: x }));

  pointer("pointerdown", 100);
  pointer("pointermove", 135);
  expect(column.style.width).toBe(`${String(width + 35)}px`);
  expect(storage()).toBe(before);
  pointer("pointercancel", 135);
  expect(column.style.width).toBe(`${String(width)}px`);
  expect(storage()).toBe(before);

  pointer("pointerdown", 100);
  pointer("pointermove", 135);
  pointer("pointerup", 145);
  expect(column.style.width).toBe(`${String(width + 45)}px`);
  expect(JSON.parse(storage() ?? "{}")).toMatchObject({ widths: { album: width + 45 } });
});

test("TAG_GRID_5 a shared editor switches cells and Escape restores focus", async () => {
  setup();
  renderApp("/library?profile=main&tab=browse");
  await screen.findAllByTestId("grid-row");
  const first = cellOf("album:a1", "album");
  const second = cellOf("album:a2", "album");
  fireEvent.keyDown(first, { key: "Enter" });
  const input = await screen.findByLabelText("album value", { selector: "input" });
  expect(input).toHaveValue(first.textContent);
  fireEvent.change(input, { target: { value: "discard this draft" } });

  fireEvent.doubleClick(second);
  const next = await screen.findByLabelText("album value", { selector: "input" });
  expect(next).toHaveValue(second.textContent);
  expect(screen.getAllByTestId("cell-editor")).toHaveLength(1);
  fireEvent.keyDown(next, { key: "Escape" });
  expect(second).toHaveFocus();
  expect(screen.queryByTestId("cell-editor")).not.toBeInTheDocument();
});

test("TAG_GRID_5 edits stay pending, shown as before → after", async () => {
  const { calls: all } = setup();
  renderApp("/library?profile=main&tab=browse");
  await waitFor(() => {
    expect(screen.getAllByTestId("grid-row")).toHaveLength(2);
  });
  await editCell("album:a1", "year", "2002");
  const cell = cellOf("album:a1", "year");
  expect(cell).toHaveAttribute("data-pending", "true");
  expect(cell).toHaveTextContent("2001 → 2002");
  expect(calls(all, "POST", "/api/profiles/main/changes")).toHaveLength(0);
  expect(screen.getByTestId("pending")).toHaveTextContent("1 pending edit");
  // Back to the value it had: no edit.
  await editCell("album:a1", "year", "2001");
  expect(cellOf("album:a1", "year")).not.toHaveAttribute("data-pending");
});

test("TAG_GRID_5 multi-value fields are edited as a list of entries", async () => {
  const { calls: all } = setup();
  renderApp("/library?profile=main&tab=browse");
  await waitFor(() => {
    expect(screen.getAllByTestId("grid-row")).toHaveLength(2);
  });
  expect(cellOf("album:a1", "genres")).toHaveTextContent("Rock");
  fireEvent.doubleClick(cellOf("album:a1", "genres"));
  const input = await screen.findByLabelText("genres entries", { selector: "input" });
  fireEvent.change(input, { target: { value: "Pop; Jazz" } });
  fireEvent.keyDown(input, { key: "Enter" });
  fireEvent.click(screen.getByRole("button", { name: "Done" }));
  await waitFor(() => {
    expect(calls(all, "POST", "/api/profiles/main/changes/check").length).toBeGreaterThan(0);
  });
  const body = calls(all, "POST", "/api/profiles/main/changes/check").at(-1)?.body as {
    targets: { changes: { new: unknown }[] }[];
  };
  expect(body.targets[0]?.changes[0]?.new).toEqual(["Rock", "Pop; Jazz"]);
});

test("TAG_GRID_6 Set field adds a pending edit to each selected row", async () => {
  setup();
  renderApp("/library?profile=main&tab=browse");
  await waitFor(() => {
    expect(screen.getAllByTestId("grid-row")).toHaveLength(2);
  });
  fireEvent.click(screen.getByLabelText("Select all"));
  fireEvent.click(screen.getByRole("button", { name: "Set field…" }));
  fireEvent.change(await screen.findByLabelText("Field", { selector: "input" }), {
    target: { value: "year" },
  });
  fireEvent.change(screen.getByLabelText("Value"), { target: { value: "2010" } });
  fireEvent.click(screen.getByRole("button", { name: "Add pending edits" }));
  await waitFor(() => {
    expect(cellOf("album:a2", "year")).toHaveTextContent("1999 → 2010");
  });
  expect(cellOf("album:a1", "year")).toHaveTextContent("2001 → 2010");
  fireEvent.click(screen.getByRole("button", { name: "Delete field…" }));
  fireEvent.change(await screen.findByLabelText("Field", { selector: "input" }), {
    target: { value: "year" },
  });
  fireEvent.click(screen.getByRole("button", { name: "Add pending edits" }));
  await waitFor(() => {
    expect(cellOf("album:a1", "year")).toHaveTextContent("2001 → (deleted)");
  });
});

test("TAG_GRID_6 Set field prefills the value the selected rows share", async () => {
  setup();
  renderApp("/library?profile=main&tab=browse");
  await waitFor(() => {
    expect(screen.getAllByTestId("grid-row")).toHaveLength(2);
  });
  fireEvent.click(screen.getByLabelText("Select all"));
  fireEvent.click(screen.getByRole("button", { name: "Set field…" }));
  const field = await screen.findByLabelText("Field", { selector: "input" });
  const value = () => screen.getByLabelText("Value");
  // Same on every row: prefilled.
  fireEvent.change(field, { target: { value: "albumartist" } });
  expect(value()).toHaveValue("Band");
  expect(value()).not.toHaveAttribute("placeholder");
  // Rows differ: empty, with a placeholder.
  fireEvent.change(field, { target: { value: "year" } });
  expect(value()).toHaveValue("");
  expect(value()).toHaveAttribute("placeholder", "(several values)");
  // Absent on every row: empty, no placeholder.
  fireEvent.change(field, { target: { value: "comments" } });
  expect(value()).toHaveValue("");
  expect(value()).not.toHaveAttribute("placeholder");
  // Applying the prefill unchanged adds no pending edit.
  fireEvent.change(field, { target: { value: "albumartist" } });
  fireEvent.click(screen.getByRole("button", { name: "Add pending edits" }));
  expect(cellOf("album:a1", "albumartist")).not.toHaveTextContent("→");

  // Typed text survives a field change; Cancel then reopen starts fresh.
  fireEvent.click(screen.getByRole("button", { name: "Set field…" }));
  fireEvent.change(await screen.findByLabelText("Field", { selector: "input" }), {
    target: { value: "albumartist" },
  });
  fireEvent.change(value(), { target: { value: "Band (Deluxe)" } });
  fireEvent.change(screen.getByLabelText("Field", { selector: "input" }), {
    target: { value: "album" },
  });
  expect(value()).toHaveValue("Band (Deluxe)");
  fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
  fireEvent.click(screen.getByRole("button", { name: "Set field…" }));
  expect(await screen.findByLabelText("Field", { selector: "input" })).toHaveValue("");
  expect(value()).toHaveValue("");

  // Pending edits count: after setting year on both rows, the prefill is the new value.
  fireEvent.change(screen.getByLabelText("Field", { selector: "input" }), {
    target: { value: "year" },
  });
  fireEvent.change(value(), { target: { value: "2010" } });
  fireEvent.click(screen.getByRole("button", { name: "Add pending edits" }));
  await waitFor(() => {
    expect(cellOf("album:a2", "year")).toHaveTextContent("1999 → 2010");
  });
  fireEvent.click(screen.getByRole("button", { name: "Set field…" }));
  fireEvent.change(await screen.findByLabelText("Field", { selector: "input" }), {
    target: { value: "year" },
  });
  expect(value()).toHaveValue("2010");
});

test("TAG_GRID_6 Set field leaves a list with several entries empty", async () => {
  setup({ library: () => page(2001, { genres: ["Rock", "Pop"] }) });
  renderApp("/library?profile=main&tab=browse");
  await waitFor(() => {
    expect(screen.getAllByTestId("grid-row")).toHaveLength(2);
  });
  fireEvent.click(screen.getByLabelText("Select album:a1"));
  fireEvent.click(screen.getByRole("button", { name: "Set field…" }));
  fireEvent.change(await screen.findByLabelText("Field", { selector: "input" }), {
    target: { value: "genres" },
  });
  expect(screen.getByLabelText("Value")).toHaveValue("");
  expect(screen.getByLabelText("Value")).toHaveAttribute("placeholder", "(several list entries)");
});

test("TAG_GRID_7 problems show on the cell and block Apply", async () => {
  setup({
    check: (call) => ({
      problems: [
        { target: { scope: "album", id: "a1" }, field: "year", message: "expects a whole number" },
      ],
      targets: (call.body as { targets: unknown[] }).targets,
    }),
  });
  renderApp("/library?profile=main&tab=browse");
  await waitFor(() => {
    expect(screen.getAllByTestId("grid-row")).toHaveLength(2);
  });
  await editCell("album:a1", "year", "soon");
  await waitFor(() => {
    expect(cellOf("album:a1", "year")).toHaveAttribute("data-problem", "true");
  });
  expect(cellOf("album:a1", "year")).toHaveAttribute("title", "expects a whole number");
  expect(screen.getByTestId("problems")).toHaveTextContent("1 problem");
  expect(screen.getByRole("button", { name: "Apply" })).toBeDisabled();
});

async function applied(o: Opts = {}) {
  const api = setup(o);
  renderApp("/library?profile=main&tab=browse");
  await waitFor(() => {
    expect(screen.getAllByTestId("grid-row")).toHaveLength(2);
  });
  await editCell("album:a1", "year", "2002");
  const apply = screen.getByRole("button", { name: "Apply" });
  await waitFor(() => {
    expect(apply).toBeEnabled();
  });
  fireEvent.click(apply);
  await waitFor(() => {
    expect(calls(api.calls, "POST", "/api/profiles/main/changes")).toHaveLength(1);
  });
  await waitFor(() => {
    expect(rowOf("album:a1")).toHaveAttribute("data-busy", "true");
  });
  return api;
}

test("TAG_GRID_8 Apply sends all pending edits with the values the user saw", async () => {
  const api = await applied();
  const body = calls(api.calls, "POST", "/api/profiles/main/changes")[0]?.body;
  expect(body).toEqual({
    targets: [
      {
        target: { scope: "album", id: "a1" },
        album: "a1",
        changes: [{ field: "year", op: "set", old: 2001, new: "2002" }],
      },
    ],
  });
  expect(screen.queryByTestId("pending")).not.toBeInTheDocument();
});

test("TAG_GRID_10 applied edits refresh from a new query", async () => {
  let year = 2001;
  const api = await applied({ library: () => page(year) });
  const before = calls(api.calls, "GET", "/api/profiles/main/library").length;
  year = 2002;
  await emit("changeset.applied", { changeset_id: "cs1", write_failures: [] }, 1);
  await emit("job.finished", { job_id: "j1", state: "succeeded" }, 2);
  await waitFor(() => {
    expect(calls(api.calls, "GET", "/api/profiles/main/library").length).toBeGreaterThan(before);
  });
  await waitFor(() => {
    expect(cellOf("album:a1", "year")).toHaveTextContent("2002");
  });
  expect(rowOf("album:a1")).not.toHaveAttribute("data-busy");
  expect(screen.getByTestId("notice")).toHaveTextContent("Edits applied.");
});

test("TAG_GRID_10 events before the Apply response are not lost", async () => {
  setup();
  renderApp("/library?profile=main&tab=browse");
  await waitFor(() => {
    expect(screen.getAllByTestId("grid-row")).toHaveLength(2);
  });
  // The stream reports the outcome first; the page matches it once Apply returns.
  await emit("changeset.applied", { changeset_id: "cs1", write_failures: [] }, 1);
  await emit("job.finished", { job_id: "j1", state: "succeeded" }, 2);
  await editCell("album:a1", "year", "2002");
  const apply = screen.getByRole("button", { name: "Apply" });
  await waitFor(() => {
    expect(apply).toBeEnabled();
  });
  fireEvent.click(apply);
  await waitFor(() => {
    expect(screen.getByTestId("notice")).toHaveTextContent("Edits applied.");
  });
  expect(rowOf("album:a1")).not.toHaveAttribute("data-busy");
});

test("TAG_GRID_10 conflicts offer apply on top and discard", async () => {
  const api = await applied({ library: () => page(1999) });
  await emit(
    "changeset.conflicted",
    {
      changeset_id: "cs1",
      conflicts: [{ target: "album a1", field: "year", expected: 2001, current: 1999 }],
    },
    1,
  );
  const conflict = await screen.findByTestId("conflict");
  expect(conflict).toHaveTextContent("now 1999");
  await waitFor(() => {
    expect(cellOf("album:a1", "year")).toHaveTextContent("now 1999, you wanted 2002");
  });
  fireEvent.click(within(conflict).getByRole("button", { name: "Apply on top" }));
  await waitFor(() => {
    expect(cellOf("album:a1", "year")).toHaveTextContent("1999 → 2002");
  });
  expect(screen.queryByTestId("conflict")).not.toBeInTheDocument();
  await waitFor(() => {
    expect(calls(api.calls, "POST", "/api/profiles/main/changes/check").at(-1)?.body).toEqual({
      targets: [
        {
          target: { scope: "album", id: "a1" },
          album: "a1",
          changes: [{ field: "year", op: "set", old: 1999, new: "2002" }],
        },
      ],
    });
  });
});

test("TAG_GRID_10 tag-write failures show on their rows", async () => {
  await applied();
  await emit(
    "changeset.applied",
    {
      changeset_id: "cs1",
      write_failures: [{ target: "album a1", path: "/m/1.flac", error: "read-only file" }],
    },
    1,
  );
  await waitFor(() => {
    expect(rowOf("album:a1")).toHaveAttribute("title", "tags not written: read-only file");
  });
});

test("TAG_GRID_10 a failed edit job puts the edits back", async () => {
  await applied();
  await emit("job.finished", { job_id: "j1", state: "failed", error: "worker_crashed" }, 1);
  await waitFor(() => {
    expect(screen.getByTestId("notice")).toHaveTextContent("Applying failed: worker_crashed");
  });
  expect(cellOf("album:a1", "year")).toHaveAttribute("data-pending", "true");
});

function recent(state: S["ManualEdit"]["state"] = "applied"): S["ManualEdit"][] {
  return [
    {
      changeset: {
        id: "cs1",
        profile: "main",
        source: { kind: "manual", name: "ui" },
        created_at: "2026-11-12T10:00:00Z",
        targets: [
          {
            target: { scope: "album", id: "a1" },
            changes: [{ field: "year", op: "set", old: 2001, new: 2002 }],
          },
        ],
      },
      state,
      journal_id: state === "applied" ? "e1" : null,
      undo_journal_id: null,
    },
  ];
}

test("TAG_GRID_11 recent edits with Undo and its result", async () => {
  const { calls: all } = setup({ recent: () => recent() });
  renderApp("/library?profile=main&tab=browse");
  const item = await screen.findByTestId("recent-edit");
  expect(item).toHaveTextContent("year");
  expect(item).toHaveTextContent("applied");
  fireEvent.click(within(item).getByRole("button", { name: "Undo" }));
  await waitFor(() => {
    expect(calls(all, "POST", "/api/profiles/main/journal/e1/undo")).toHaveLength(1);
  });
  await emit(
    "job.finished",
    {
      job_id: "j2",
      state: "failed",
      result: {
        stopped_at: "e1",
        conflicts: [
          { target: "album a1", field: "year", expected: 2002, current: 2003, would_restore: 2001 },
        ],
      },
    },
    1,
  );
  await waitFor(() => {
    expect(screen.getByTestId("undo-result")).toHaveTextContent(
      "Not undone: year of album a1 is now 2003; undo would restore 2001",
    );
  });
});

test("TAG_GRID_12 preview a script on the grid's query", async () => {
  setup();
  renderApp("/library?profile=main&tab=browse");
  fireEvent.change(await screen.findByLabelText("Query"), { target: { value: "albumtype:ep" } });
  expect(screen.getByTestId("script-link")).toHaveAttribute(
    "href",
    "/scripts?profile=main&query=albumtype%3Aep",
  );
});

test("TAG_GRID_13 edits queued behind a running job say so", async () => {
  await applied({
    changes: () => ({
      status: 202,
      body: { changesets: ["cs1"], job_id: "j1", queued_behind: ["01RUN0000000000000000ABCDEF"] },
    }),
  });
  const queued = await screen.findByTestId("queued");
  expect(queued).toHaveTextContent("Your edits wait for run ABCDEF to finish");
  await emit("changeset.applied", { changeset_id: "cs1", write_failures: [] }, 1);
  await waitFor(() => {
    expect(screen.queryByTestId("queued")).not.toBeInTheDocument();
  });
});

test("TAG_GRID_14 values are shown as text, never as HTML", async () => {
  setup({ library: () => page(2001, { album: "<b>bold</b><img src=x onerror=alert(1)>" }) });
  renderApp("/library?profile=main&tab=browse");
  await waitFor(() => {
    expect(screen.getAllByTestId("grid-row")).toHaveLength(2);
  });
  const cell = cellOf("album:a1", "album");
  expect(cell).toHaveTextContent("<b>bold</b><img src=x onerror=alert(1)>");
  expect(cell.querySelector("b, img")).toBeNull();
});

test("COVER_PICKER_16 LIBRARY_HUB_3 the album grid shows art thumbnails with thumb=1 only for albums with art", async () => {
  setup({ library: () => page(2001, { art_sha256: "ab".repeat(32) }) });
  renderApp("/library?profile=main&tab=browse");
  await screen.findAllByTestId("grid-row");
  expect(screen.getByRole("columnheader", { name: /Art/ })).toBeInTheDocument();
  const art = within(rowOf("album:a1")).getByTestId("art-cell");
  expect(art.querySelector("img")?.getAttribute("src")).toBe(
    `/api/albums/a1/art?profile=main&thumb=1&v=${"ab".repeat(8)}`,
  );
  expect(art.querySelector("img")?.getAttribute("loading")).toBe("lazy");
  // Album a2 has neither art_sha256 nor artpath, so no /art request is triggered.
  const noArt = within(rowOf("album:a2")).getByTestId("art-cell");
  expect(noArt.querySelector("img")).toBeNull();
});

test("COVER_PICKER_2 COVER_PICKER_3 COVER_PICKER_14 change cover searches for the album and sets it as a manual edit", async () => {
  const api = mockApi({
    "GET /api/profiles": () => profiles(),
    "GET /api/profiles/main/library": () => page(2001, { art_sha256: "ab".repeat(32) }),
    "GET /api/profiles/main/library/config": () => defaultConfig(),
    "GET /api/profiles/main/library/promote-targets": () => [],
    "GET /api/profiles/main/changes": () => [],
    "GET /api/profiles/main/albums/a1/cover-query": () => ({
      query: { artist: "Band", album: "Live", year: 2001 },
      label: "Band - Live",
      art_sha256: "ab".repeat(32),
    }),
    "GET /api/profiles/main/covers": () => ({
      providers: [{ name: "deezer", enabled: true, weight: 1 }],
      registered: ["deezer"],
      profile_hash: "h1",
    }),
    "POST /api/covers/search": () => ({ status: 202, body: { search_id: "s1" } }),
    "POST /api/profiles/main/albums/a1/cover": () => ({
      status: 202,
      body: { changeset_id: "cs9", job_id: "j9", sha256: "cd".repeat(32), queued_behind: [] },
    }),
  });
  renderApp("/library?profile=main&tab=browse");
  await screen.findAllByTestId("grid-row");
  fireEvent.click(screen.getByRole("button", { name: "Change cover of Live" }));
  const picker = await screen.findByTestId("cover-picker");
  expect(within(picker).getByLabelText("Album")).toHaveValue("Live");
  expect(within(picker).getByTestId("current-art")).toBeInTheDocument();
  const streams = FakeEventSource.instances.filter((s) => s.url === STREAM);
  expect(streams).toHaveLength(1);
  act(() => {
    for (const s of streams) s.open();
  });
  await waitFor(() => {
    expect(calls(api.calls, "POST", "/api/covers/search")).toHaveLength(1);
  });
  expect(calls(api.calls, "POST", "/api/covers/search")[0]?.body).toMatchObject({
    album_id: "a1",
    review_id: null,
    providers: ["deezer"],
  });
  const candidate = {
    id: "c1",
    provider: "deezer",
    image_url: "https://e-cdns-images.dzcdn.net/c1.jpg",
    width: 1000,
    height: 1000,
    match_confidence: 1,
    score: 1,
    size_score: 1,
    filtered: null,
  };
  act(() => {
    for (const s of streams)
      s.emit("covers.done", {
        type: "covers.done",
        data: { search_id: "s1", ranked: [candidate], hidden: [], dropped: {} },
      });
  });
  const card = await within(picker).findByTestId("cover-candidate");
  fireEvent.click(within(card).getByRole("button", { name: "Use this cover" }));
  await waitFor(() => {
    expect(calls(api.calls, "POST", "/api/profiles/main/albums/a1/cover")).toHaveLength(1);
  });
  expect(calls(api.calls, "POST", "/api/profiles/main/albums/a1/cover")[0]?.body).toEqual({
    candidate_id: "c1",
    old_sha256: "ab".repeat(32),
    hold: false,
  });
  act(() => {
    for (const s of streams) {
      s.emit("changeset.applied", { type: "changeset.applied", data: { changeset_id: "cs9" } });
      s.emit("job.finished", { type: "job.finished", data: { job_id: "j9", state: "succeeded" } });
    }
  });
  expect(await within(picker).findByTestId("decision-sent")).toHaveTextContent("Cover set");
});

test("FILE_TAGS_7 columns written to the files as tags are marked", async () => {
  setup({ library: () => ({ ...page(), file_tags: ["album"] }) });
  renderApp("/library?profile=main&tab=browse");
  expect(await screen.findByLabelText("written to files")).toBeInTheDocument();
  expect(screen.getByTitle("album: also written to the files as a tag")).toBeInTheDocument();
});

test("LIBRARY_HUB_12 overview is the default tab and does not auto-run the tag grid query", async () => {
  const { calls: all } = setup();
  renderApp("/library?profile=main");
  expect(await screen.findByTestId("library-overview")).toBeInTheDocument();
  expect(await screen.findByTestId("filter-missing-art")).toHaveTextContent("Missing cover art");
  expect(calls(all, "GET", "/api/profiles/main/library")).toHaveLength(0);

  // Clicking a quick filter switches to Browse with that query pre-filled.
  fireEvent.click(screen.getByTestId("filter-missing-art"));
  await waitFor(() => {
    expect(screen.getByLabelText("Query")).toHaveValue("^artpath::.");
  });
});

test("LIBRARY_HUB_1 LIBRARY_HUB_12 overview shows uninitialized DB banner without an error", async () => {
  setup({
    stats: () => ({
      ...defaultStats(),
      albums: 0,
      items: 0,
      artists: 0,
      formats: [],
      recent: [],
      db_initialized: false,
    }),
  });
  renderApp("/library?profile=main");
  expect(await screen.findByTestId("db-uninitialized")).toBeInTheDocument();
  expect(screen.queryByTestId("overview-error")).not.toBeInTheDocument();
});

test("LIBRARY_HUB_2 expanding an album with lazy items fetches its tracks on demand", async () => {
  const { calls: all } = setup({
    library: (call) => {
      if (call.search.get("album") === "a1") return page();
      return {
        ...page(),
        albums: page().albums.map((a) => ({ ...a, items: [] })),
        item_counts: { a1: 2, a2: 1 },
      };
    },
  });
  renderApp("/library?profile=main&tab=browse");
  await waitFor(() => {
    expect(screen.getAllByTestId("grid-row")).toHaveLength(2);
  });
  fireEvent.click(within(rowOf("album:a1")).getByRole("button", { name: "Expand" }));
  await waitFor(() => {
    expect(screen.getAllByTestId("grid-row")).toHaveLength(4);
  });
  expect(cellOf("item:i1", "title")).toHaveTextContent("One");
  expect(
    calls(all, "GET", "/api/profiles/main/library").some(
      (c) => c.search.get("album") === "a1" && c.search.get("include_items") === "true",
    ),
  ).toBe(true);
});

test("LIBRARY_HUB_12 actions tab runs prune scan, duplicates, path drift and custom command trust", async () => {
  let trusted = false;
  mockApi({
    "GET /api/profiles": () => profiles(),
    "GET /api/profiles/main/library/stats": () => defaultStats(),
    "GET /api/profiles/main/library/config": () => ({
      saved_queries: [],
      library_commands: [
        {
          name: "List FLAC",
          command: "ls",
          args: ["-a"],
          description: "List albums",
          query: "",
          limit: 200,
          read_only: true,
        },
      ],
      commands_sha256: "ab".repeat(32),
      commands_trusted: trusted,
      protect_fields: ["year"],
    }),
    "POST /api/profiles/main/library/commands/trust": () => {
      trusted = true;
      return {
        saved_queries: [],
        library_commands: [],
        commands_sha256: "ab".repeat(32),
        commands_trusted: true,
        protect_fields: ["year"],
      };
    },
    "GET /api/profiles/main/scripts": () => [],
    "GET /api/workflows": () => [],
    "POST /api/profiles/main/library/prune-scan": () => ({
      checked: 2,
      missing: [
        { id: "a1", label: "Band - Live", path: "/m/Band/Live", item_count: 2, missing_count: 2 },
      ],
      partial: [],
    }),
    "GET /api/profiles/main/library/duplicates": () => [
      {
        key: "band - live",
        entries: [
          {
            id: "a1",
            album_id: "a1",
            label: "Band - Live",
            year: 2001,
            format: "FLAC",
            bitrate: 900000,
            path: "/m/1",
            item_count: 2,
          },
          {
            id: "a2",
            album_id: "a2",
            label: "Band - Live",
            year: 2001,
            format: "MP3",
            bitrate: 320000,
            path: "/m/2",
            item_count: 2,
          },
        ],
      },
    ],
    "GET /api/profiles/main/library/path-drift": () => ({
      checked: 2,
      drifted: 1,
      truncated: false,
      albums: [
        {
          id: "a1",
          label: "Band - Live",
          current_dir: "/old/Live",
          expected_dir: "/music/Band/Live",
          item_count: 2,
          drifted_files: 2,
        },
      ],
    }),
  });
  renderApp("/library?profile=main&tab=actions");
  expect(await screen.findByTestId("library-actions")).toBeInTheDocument();

  fireEvent.click(screen.getByTestId("prune-scan-btn"));
  expect(await screen.findByTestId("prune-scan-result")).toHaveTextContent("1 completely missing");

  fireEvent.click(screen.getByTestId("dup-scan-btn"));
  expect(await screen.findByTestId("dup-scan-result")).toHaveTextContent("Found 1 duplicate group");

  fireEvent.click(screen.getByTestId("drift-scan-btn"));
  expect(await screen.findByTestId("drift-scan-result")).toHaveTextContent("1 out of place");

  fireEvent.click(await screen.findByTestId("trust-commands-btn"));
  await waitFor(() => {
    expect(screen.queryByTestId("trust-commands-btn")).not.toBeInTheDocument();
  });
});

test("LIBRARY_HUB_13 letter bar ANDs an artist-initial term with the typed query", async () => {
  const { calls: all } = setup({
    letterBar: { skip_words: ["Die"] },
    library: (call) => ({
      ...page(call.search.get("query") === "genre:metal" ? 2001 : 2002),
      truncated: true,
      matched: 500,
      offset: Number(call.search.get("offset") ?? 0),
    }),
  });
  renderApp("/library?profile=main&tab=browse");
  await waitFor(() => {
    expect(screen.getAllByTestId("grid-row")).toHaveLength(2);
  });
  const lastQuery = () => calls(all, "GET", "/api/profiles/main/library").at(-1)?.search;
  fireEvent.change(screen.getByLabelText("Query"), { target: { value: "genre:metal" } });
  await waitFor(() => {
    expect(lastQuery()?.get("query")).toBe("genre:metal");
  });
  fireEvent.click(screen.getByRole("button", { name: "Next" }));
  await waitFor(() => {
    expect(lastQuery()?.get("offset")).toBe("100");
  });
  const bar = screen.getByRole("toolbar", { name: "Album artist initial" });
  fireEvent.click(within(bar).getByRole("button", { name: "A" }));
  fireEvent.click(within(bar).getByRole("button", { name: "F" }), { shiftKey: true });
  await waitFor(() => {
    const q = lastQuery()?.get("query") ?? "";
    expect(q.startsWith("genre:metal 'albumartist::(?i)^(?:(?:Die) |(?!(?:Die) ))[a")).toBe(true);
    expect(q).toContain("f]'");
  });
  expect(lastQuery()?.get("offset") ?? "0").toBe("0");
  expect(within(bar).getByRole("button", { name: "C" })).toHaveAttribute("aria-pressed", "true");
  expect(within(bar).getByRole("button", { name: "G" })).toHaveAttribute("aria-pressed", "false");
  expect(screen.getByLabelText("Query")).toHaveValue("genre:metal");
  fireEvent.click(within(bar).getByRole("button", { name: "#" }));
  await waitFor(() => {
    expect(lastQuery()?.get("query")).toMatch(/^genre:metal 'albumartist::\(\?i\)\^.*\[\^a/);
  });
  fireEvent.click(within(bar).getByRole("button", { name: "Clear" }));
  await waitFor(() => {
    expect(cellOf("album:a1", "year")).toHaveTextContent("2001");
  });
});

const bigPage = () => ({ ...page(), truncated: true, matched: 500 });

test("LIBRARY_HUB_14 runs can take every match instead of the first 200", async () => {
  // Unmocked POSTs answer 404 but are still recorded, which is all this test needs.
  const { calls: all } = setup({ library: bigPage });
  renderApp("/library?profile=main&tab=browse");
  await waitFor(() => {
    expect(screen.getAllByTestId("grid-row")).toHaveLength(2);
  });
  fireEvent.click(screen.getByRole("button", { name: "Run script / action…" }));
  const dialog = await screen.findByRole("dialog");
  expect(within(dialog).getByText("First 200")).toBeInTheDocument();
  fireEvent.click(within(dialog).getByText("All 500 matching"));
  fireEvent.click(within(dialog).getByRole("button", { name: "Move / rename (review)" }));
  await waitFor(() => {
    expect(calls(all, "POST", "/api/profiles/main/library/actions/run")).toHaveLength(1);
  });
  const body = calls(all, "POST", "/api/profiles/main/library/actions/run")[0]?.body as Record<
    string,
    unknown
  >;
  expect(body).toMatchObject({ kind: "move", all: true, limit: null });
});

test("LIBRARY_HUB_15 select all N matching, then Set field starts a reviewed bulk-edit run", async () => {
  const { calls: all } = setup({ library: bigPage });
  renderApp("/library?profile=main&tab=browse");
  await waitFor(() => {
    expect(screen.getAllByTestId("grid-row")).toHaveLength(2);
  });
  fireEvent.change(screen.getByLabelText("Query"), { target: { value: "genre:metal" } });
  await waitFor(() => {
    expect(calls(all, "GET", "/api/profiles/main/library").at(-1)?.search.get("query")).toBe(
      "genre:metal",
    );
  });
  expect(screen.queryByTestId("select-all-matching")).toBeNull();
  fireEvent.click(screen.getByRole("checkbox", { name: "Select all" }));
  const banner = await screen.findByTestId("select-all-matching");
  expect(banner).toHaveTextContent("All 2 on this page are selected.");
  fireEvent.click(within(banner).getByRole("button", { name: "Select all 500 matching" }));
  expect(await screen.findByText("all 500 matching selected")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Remove…" })).toBeDisabled();

  fireEvent.click(screen.getByRole("button", { name: "Set field…" }));
  expect(await screen.findByText("Set a field on all 500 matching")).toBeInTheDocument();
  fireEvent.change(await screen.findByLabelText("Field", { selector: "input" }), {
    target: { value: "comments" },
  });
  // TAG-GRID-6: only one page is loaded, so nothing is prefilled.
  expect(screen.getByLabelText("Value")).toHaveAttribute("placeholder", "(not loaded)");
  fireEvent.change(screen.getByLabelText("Value"), {
    target: { value: "$5 50%" },
  });
  fireEvent.click(screen.getByRole("button", { name: "Start run (changes wait in review)" }));
  await waitFor(() => {
    expect(calls(all, "POST", "/api/profiles/main/library/bulk-edit")).toHaveLength(1);
  });
  expect(calls(all, "POST", "/api/profiles/main/library/bulk-edit")[0]?.body).toEqual({
    query: "genre:metal",
    album_ids: null,
    move: false,
    scope: "album",
    set: { comments: "$5 50%" },
    delete: null,
  });
  // No client-side pending edits for the page rows.
  expect(calls(all, "POST", "/api/profiles/main/changes/check")).toHaveLength(0);

  fireEvent.click(within(banner).getByRole("button", { name: "Clear selection" }));
  await waitFor(() => {
    expect(screen.queryByTestId("select-all-matching")).toBeNull();
  });
});

// -- LIBRARY-HUB-19, -20: "Move files to match" ---------------------------------------

const withMoveWith = (problem: string | null) => () => ({
  ...defaultConfig(),
  move_with: { value: "main.yaml#final-move", problem },
});

async function openSetField() {
  renderApp("/library?profile=main&tab=browse");
  await waitFor(() => {
    expect(screen.getAllByTestId("grid-row")).toHaveLength(2);
  });
  fireEvent.click(screen.getByLabelText("Select all"));
  fireEvent.click(screen.getByRole("button", { name: "Set field…" }));
  return screen.findByRole("dialog");
}

test("LIBRARY_HUB_19 no move checkbox when ui.move_with is not set", async () => {
  setup();
  const dialog = await openSetField();
  expect(within(dialog).queryByTestId("bulk-move")).toBeNull();
});

test("LIBRARY_HUB_19 move checkbox is disabled with the problem as its hint", async () => {
  setup({ config: withMoveWith("main.yaml has no step final-move") });
  const dialog = await openSetField();
  const box = await within(dialog).findByRole("checkbox", { name: "Move files to match" });
  expect(box).toBeDisabled();
  expect(dialog).toHaveTextContent("main.yaml has no step final-move");
});

test("LIBRARY_HUB_20 ticked rows with the move start a bulk-edit run on those albums", async () => {
  const { calls: all } = setup({ config: withMoveWith(null) });
  const dialog = await openSetField();
  const box = await within(dialog).findByRole("checkbox", { name: "Move files to match" });
  expect(box).not.toBeChecked();
  expect(dialog).toHaveTextContent(
    "Folders move automatically, using the folder rules of final-move in main.yaml, as soon as you accept the tag change.",
  );
  fireEvent.change(within(dialog).getByLabelText("Field", { selector: "input" }), {
    target: { value: "albumartist" },
  });
  fireEvent.change(within(dialog).getByLabelText("Value"), {
    target: { value: "Culture Shock (2)" },
  });
  expect(within(dialog).getByRole("button", { name: "Add pending edits" })).toBeInTheDocument();
  fireEvent.click(box);
  fireEvent.click(within(dialog).getByRole("button", { name: "Edit and move" }));
  await waitFor(() => {
    expect(calls(all, "POST", "/api/profiles/main/library/bulk-edit")).toHaveLength(1);
  });
  expect(calls(all, "POST", "/api/profiles/main/library/bulk-edit")[0]?.body).toEqual({
    query: "",
    album_ids: ["a1", "a2"],
    move: true,
    scope: "album",
    set: { albumartist: "Culture Shock (2)" },
    delete: null,
  });
  expect(calls(all, "POST", "/api/profiles/main/changes/check")).toHaveLength(0);
});
