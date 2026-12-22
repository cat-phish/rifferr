import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { expect, test } from "vitest";
import type { components } from "../api/schema";
import { type Call, mockApi, renderApp } from "../test-utils";
import { commonDir, relative } from "../lib/paths";
import { folders } from "./FileChangeSetView";

type S = components["schemas"];
const PROFILES = [{ name: "main", backend: "beets", vars: [], secrets: [], error: null }];
const T0 = "2026-11-18T12:00:00Z";
const RUN = "01BBBBBBBBBBBBBBBBBBBBBBBB";
const OLD = "/inbox/Abbey Road";
const NEW = "/music/Beatles, The/(1969) Abbey Road [FLAC]";
const SHA = "0".repeat(64);

function effect(
  kind: S["FileEffect"]["kind"],
  src: string,
  dst: string,
  id = "item:1",
): S["FileEffect"] {
  return {
    target: { scope: kind === "item" ? "item" : "album", id },
    kind,
    src,
    dst,
    mode: "move",
    size: 10,
    sha256: SHA,
    state: "planned",
  };
}

const FILES = [
  effect("item", `${OLD}/01 Come Together.flac`, `${NEW}/01. Come Together.flac`),
  effect("item", `${OLD}/CD2/01 Here Comes.flac`, `${NEW}/Disc 2/01. Here Comes.flac`, "item:2"),
  effect("art", `${OLD}/cover.jpg`, `${NEW}/cover.jpg`, "album:1"),
  effect("artifact", `${OLD}/Scans/back.jpg`, `${NEW}/Art/back.jpg`, "album:1"),
];

function changeset(): S["ChangeSet"] {
  return {
    id: "cs1",
    profile: "main",
    run_id: RUN,
    step_id: "into-library",
    source: { kind: "step", name: "library.move" },
    rationale: `library.move: ${OLD} -> ${NEW}`,
    created_at: T0,
    targets: [
      {
        target: { scope: "album", id: "album:1" },
        changes: [{ field: "date_added", op: "set", old: null, new: "2026-11-18" }],
      },
    ],
    files: FILES,
    stamp: { field: "date_added", format: "%Y-%m-%d" },
  };
}

test("LIBRARY_MOVE_16 helpers", () => {
  expect(commonDir(["/a/b/c.flac", "/a/b/d/e.flac"])).toBe("/a/b");
  expect(relative("/a/b/d/e.flac", "/a/b")).toBe("d/e.flac");
  expect(relative("/x/y", "/a")).toBe("/x/y");
  expect(folders(FILES)).toEqual({ from: OLD, to: NEW });
});

test("LIBRARY_MOVE_16 old and new folder and names, accepted per album", async () => {
  const { calls } = mockApi({
    "GET /api/profiles": () => PROFILES,
    "GET /api/review": () => [
      {
        busy: false,
        kind: "changeset",
        id: "cs1",
        profile: "main",
        run_id: RUN,
        workflow: "into-library",
        step_id: "into-library",
        created_at: T0,
        changeset: changeset(),
        state: "proposed",
      } satisfies S["QueueItem"],
    ],
    "POST /api/changesets/cs1/decision": () => ({ job_id: "j1" }),
  });
  renderApp("/review?profile=main");
  const card = await screen.findByTestId("file-changeset");
  expect(within(card).getByTestId("old-folder")).toHaveTextContent(OLD);
  expect(within(card).getByTestId("new-folder")).toHaveTextContent(NEW);
  // One line per album; the files and the date note fold away (UI-REFRESH-21).
  expect(within(card).queryByTestId("file-effect")).toBeNull();
  expect(within(card).queryByTestId("file-stamp")).toBeNull();
  fireEvent.click(within(card).getByRole("button", { name: "Show the 4 files" }));
  expect(within(card).getByTestId("file-stamp")).toHaveTextContent("Sets date_added");
  const rows = within(card).getAllByTestId("file-effect");
  expect(rows.map((r) => r.dataset.kind)).toEqual(["item", "item", "art", "artifact"]);
  expect(within(rows[1] as HTMLElement).getByTestId("old-name")).toHaveTextContent(
    "CD2/01 Here Comes.flac",
  );
  expect(within(rows[1] as HTMLElement).getByTestId("new-name")).toHaveTextContent(
    "Disc 2/01. Here Comes.flac",
  );
  expect(within(rows[3] as HTMLElement).getByTestId("new-name")).toHaveTextContent("Art/back.jpg");
  expect(within(card).queryAllByRole("checkbox")).toEqual([]); // never file by file
  // The main actions sit in the item's header row (UI-REFRESH-10).
  const item = card.closest<HTMLElement>('[data-testid="queue-item"]') as HTMLElement;
  const actions = within(item).getByTestId("item-actions");
  fireEvent.click(within(actions).getByRole("button", { name: "Move album" }));
  // Decided: the item leaves the waiting list at once (UI-REFRESH-20).
  await waitFor(() => {
    expect(actions).not.toBeInTheDocument();
  });
  await waitFor(() => {
    const posted = calls.filter((c: Call) => c.path === "/api/changesets/cs1/decision");
    expect(posted.map((c) => c.body)).toEqual([{ decision: "accept", note: null }]);
  });
});

test("UI_REFRESH_21 a stage of library moves offers Move all N", async () => {
  const move = (id: string): S["QueueItem"] => ({
    busy: false,
    kind: "changeset",
    id,
    profile: "main",
    run_id: RUN,
    workflow: "into-library",
    step_id: "into-library",
    created_at: T0,
    changeset: { ...changeset(), id },
    state: "proposed",
  });
  const { calls } = mockApi({
    "GET /api/profiles": () => PROFILES,
    "GET /api/review": () => [move("cs1"), move("cs2")],
    "POST /api/changesets/cs1/decision": () => ({ job_id: "j1" }),
    "POST /api/changesets/cs2/decision": () => ({ job_id: "j2" }),
  });
  renderApp("/review?profile=main");
  fireEvent.click(await screen.findByRole("button", { name: "Move all 2" }));
  expect(await screen.findByTestId("bulk-confirm")).toHaveTextContent(
    "Move 2 albums of into-library?",
  );
  fireEvent.click(screen.getByRole("button", { name: "Move 2" }));
  await waitFor(() => {
    expect(calls.filter((c) => c.method === "POST").map((c) => c.path)).toEqual([
      "/api/changesets/cs1/decision",
      "/api/changesets/cs2/decision",
    ]);
  });
});

test("LIBRARY_MOVE_18 TAG_GRID_16 the album check: cover with its size, show fields, changes marked", async () => {
  const cs: S["ChangeSet"] = {
    ...changeset(),
    album: { scope: "album", id: "album:1" },
    show: { album: ["album", "label"], item: ["track", "title", "length"] },
  };
  const { calls } = mockApi({
    "GET /api/profiles": () => PROFILES,
    "GET /api/review": () => [
      {
        busy: false,
        kind: "changeset",
        id: "cs1",
        profile: "main",
        run_id: RUN,
        workflow: "into-library",
        step_id: "into-library",
        created_at: T0,
        changeset: cs,
        state: "proposed",
      } satisfies S["QueueItem"],
    ],
    "GET /api/changesets/cs1/before": () => ({
      album_id: "album:1",
      album: { genre: "Rock" },
      items: { "item:2": { title: "here comes" } },
      folder: [{ path: "/inbox/1.flac", tags: { track: 1, title: "Come Together" } }],
    }),
    "GET /api/profiles/main/library": () => ({
      albums: [
        {
          id: "album:1",
          path: NEW,
          fields: { album: "Abbey Road", label: "Apple", genre: "Pop", albumartist: "The Beatles" },
          items: [
            {
              id: "item:1",
              path: "x",
              fields: { track: 1, title: "Come Together", length: 259.6 },
            },
            {
              id: "item:2",
              path: "y",
              fields: { track: 2, title: "Here Comes", not_on_release: "1" },
            },
          ],
        },
      ],
      album_fields: [],
      item_fields: [],
      truncated: false,
      field_kinds: { length: "duration" },
    }),
  });
  renderApp("/review?profile=main");
  const check = await screen.findByTestId("album-check");
  await waitFor(() => {
    expect(within(check).getByTestId("album-check-album")).toHaveTextContent("Apple");
  });
  const albumRows = within(check).getByTestId("album-check-album").querySelectorAll("tr");
  // The show list, then the field the run changed.
  expect([...albumRows].map((r) => r.dataset.field)).toEqual(["album", "label", "genre"]);
  const genre = albumRows[2] as HTMLElement;
  expect(within(genre).getByText("changed")).toBeInTheDocument();
  expect(within(albumRows[0] as HTMLElement).queryByText("changed")).toBeNull();
  const tracks = within(check).getByTestId("album-check-items");
  const second = tracks.querySelector('tr[data-item="item:2"] td[data-field="title"]');
  expect(second?.querySelector('[data-changed="true"]')).not.toBeNull();
  const first = tracks.querySelector('tr[data-item="item:1"] td[data-field="title"]');
  expect(first?.querySelector('[data-changed="true"]')).toBeNull();
  // IMPORT-EXTRAS-6: a file the matched release doesn't list is marked.
  const marked = tracks.querySelectorAll('[data-testid="not-on-release"]');
  expect(marked).toHaveLength(1);
  expect(tracks.querySelector('tr[data-item="item:2"]')).toContainElement(marked[0] as HTMLElement);
  // Durations as m:ss (TAG-GRID-16).
  const length = tracks.querySelector('tr[data-item="item:1"] td[data-field="length"]');
  expect(length).toHaveTextContent("4:20");
  // A thumbnail in the card and the original image in the full-size dialog.
  const img = within(check).getByRole("img", { name: /^Cover of The Beatles - Abbey Road$/ });
  expect(img).toHaveAttribute("src", "/api/albums/album%3A1/art?profile=main&size=600");
  fireEvent.click(within(check).getByRole("button", { name: "Show the cover full size" }));
  const full = await screen.findByRole("img", { name: /Cover of .* full size/ });
  expect(full).toHaveAttribute("src", "/api/albums/album%3A1/art?profile=main");
  Object.defineProperty(full, "naturalWidth", { value: 1200 });
  Object.defineProperty(full, "naturalHeight", { value: 1000 });
  fireEvent.load(full);
  expect(within(check).getByTestId("cover-size")).toHaveTextContent("1200×1000 px");
  expect(within(check).getByRole("button", { name: "Change cover" })).toBeInTheDocument();
  expect(calls.some((c: Call) => c.path === "/api/profiles/main/library")).toBe(true);
});

function queueItem(cs: S["ChangeSet"]): S["QueueItem"] {
  return {
    busy: false,
    kind: "changeset",
    id: cs.id,
    profile: "main",
    run_id: RUN,
    workflow: "w",
    step_id: cs.step_id ?? null,
    created_at: T0,
    changeset: cs,
    state: "proposed",
  };
}

test("COVERS_RESIZE_6 a file ChangeSet that also changes the cover shows its rationale", async () => {
  const resize: S["ChangeSet"] = {
    ...changeset(),
    step_id: "art-size",
    source: { kind: "step", name: "covers.resize" },
    rationale: "cover 3000x3000 -> 1200x1200; original kept as cover-hires.jpg",
    stamp: null,
    targets: [
      {
        target: { scope: "album", id: "album:1" },
        changes: [{ field: "art_sha256", op: "set", old: SHA, new: "1".repeat(64) }],
      },
    ],
    files: [
      {
        ...effect("artifact", "/art/00/orig.jpg", `${NEW}/cover-hires.jpg`, "album:1"),
        mode: "copy",
      },
    ],
  };
  mockApi({
    "GET /api/profiles": () => PROFILES,
    "GET /api/review": () => [queueItem(resize)],
  });
  renderApp("/review?profile=main");
  expect(await screen.findByTestId("file-changeset-rationale")).toHaveTextContent(
    "cover 3000x3000 -> 1200x1200; original kept as cover-hires.jpg",
  );
});

test("COVERS_RESIZE_6 a plain library move shows no rationale line", async () => {
  mockApi({
    "GET /api/profiles": () => PROFILES,
    "GET /api/review": () => [queueItem(changeset())],
  });
  renderApp("/review?profile=main");
  await screen.findByText("Library move");
  expect(screen.queryByTestId("file-changeset-rationale")).toBeNull();
});

test("LIBRARY_MOVE_6c a move with subfolder cover copies still labels as Move album", async () => {
  const base = changeset();
  const withSubfolderArt: S["ChangeSet"] = {
    ...base,
    files: [
      ...(base.files ?? []),
      {
        ...effect("artifact", `${OLD}/cover.jpg`, `${NEW}/Disc 1/cover.jpg`, "album:1"),
        mode: "copy",
      },
    ],
  };
  mockApi({
    "GET /api/profiles": () => PROFILES,
    "GET /api/review": () => [queueItem(withSubfolderArt)],
  });
  renderApp("/review?profile=main");
  const item = await screen.findByTestId("file-changeset");
  expect(within(item).getByText("move")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Move album" })).toBeInTheDocument();
});

test("REVIEW_QUEUE_22 the move card offers Back to the earlier gate", async () => {
  const { calls } = mockApi({
    "GET /api/profiles": () => PROFILES,
    "GET /api/review": () => [
      {
        busy: false,
        kind: "changeset",
        id: "cs1",
        profile: "main",
        run_id: RUN,
        workflow: "into-library",
        step_id: "into-library",
        created_at: T0,
        changeset: changeset(),
        state: "proposed",
        back_to: "final-write",
        back_album: "album-1",
      } satisfies S["QueueItem"],
    ],
    [`POST /api/runs/${RUN}/lanes/album-1/back`]: () => ({
      key: "album-1",
      label: "Abbey Road",
      state: "active",
      position: "final-write",
      holds: [],
      steps: {},
    }),
  });
  renderApp("/review?profile=main");
  const card = await screen.findByTestId("file-changeset");
  const item = card.closest<HTMLElement>('[data-testid="queue-item"]') as HTMLElement;
  const actions = within(item).getByTestId("item-actions");
  expect(within(actions).getByRole("button", { name: "Reject" })).toBeInTheDocument();
  fireEvent.click(within(actions).getByRole("button", { name: "Back to final-write" }));
  await waitFor(() => {
    const posted = calls.filter((c: Call) => c.path === `/api/runs/${RUN}/lanes/album-1/back`);
    expect(posted.map((c) => c.body)).toEqual([{ to_step: "final-write" }]);
  });
});

test("LIBRARY_MOVE_16a per-album destination tree starts collapsed and expands per level without a cycle button", async () => {
  mockApi({
    "GET /api/profiles": () => PROFILES,
    "GET /api/review": () => [queueItem(changeset())],
  });
  renderApp("/review?profile=main");
  const card = await screen.findByTestId("file-changeset");
  const tree = within(card).getByTestId("destination-tree");
  // Individual album tree has no cycle button.
  expect(within(tree).queryByTestId("tree-cycle")).toBeNull();
  expect(within(tree).getByTestId("tree-root")).toHaveTextContent("/music/");
  // Starts collapsed at artist folder.
  expect(within(tree).queryAllByTestId("tree-file")).toHaveLength(0);
  const artistToggle = within(tree).getByRole("button", { name: /Beatles, The\// });
  expect(artistToggle).toHaveAttribute("aria-expanded", "false");
  fireEvent.click(artistToggle);
  const albumToggle = within(tree).getByRole("button", { name: /\(1969\) Abbey Road \[FLAC\]\// });
  expect(albumToggle).toHaveAttribute("aria-expanded", "false");
  fireEvent.click(albumToggle);
  // Direct album files visible, subfolders still collapsed.
  expect(within(tree).getAllByTestId("tree-file")).toHaveLength(2);
  fireEvent.click(within(tree).getByRole("button", { name: /Art\// }));
  fireEvent.click(within(tree).getByRole("button", { name: /Disc 2\// }));
  const files = within(tree).getAllByTestId("tree-file");
  expect(files).toHaveLength(4);
  expect(files.map((f) => f.dataset.kind)).toEqual(["artifact", "item", "item", "art"]);
});

test("LIBRARY_MOVE_16b combined stage tree starts collapsed, cycles levels and jumps to album cards", async () => {
  const collabDir = "/music/ᐧCollaborations/A ∕ B -- Duet (2020) [FLAC]";
  const cs2: S["ChangeSet"] = {
    ...changeset(),
    id: "cs2",
    files: [effect("item", "/inbox/Duet/01.flac", `${collabDir}/01. Duet.flac`, "item:9")],
  };
  mockApi({
    "GET /api/profiles": () => PROFILES,
    "GET /api/review": () => [queueItem(changeset()), queueItem(cs2)],
  });
  renderApp("/review?profile=main");
  const panel = await screen.findByTestId("combined-tree-panel");
  const toggle = within(panel).getByTestId("combined-tree-toggle");
  expect(toggle).toHaveAttribute("aria-expanded", "false");
  expect(toggle).toHaveTextContent("Destination file tree · 2 albums · 5 files");
  expect(within(panel).queryByTestId("destination-tree")).toBeNull();

  // Open combined tree: collapsed by default at artist level.
  fireEvent.click(toggle);
  const tree = within(panel).getByTestId("destination-tree");
  expect(within(tree).getByTestId("tree-level")).toHaveTextContent("Collapsed");
  expect(within(tree).getAllByTestId("tree-folder")).toHaveLength(2);

  // Cycle: Collapsed -> Artists -> Albums -> All files -> Collapsed
  const cycle = within(tree).getByTestId("tree-cycle");
  expect(cycle).toHaveTextContent("Expand: Artists");
  fireEvent.click(cycle);
  expect(within(tree).getByTestId("tree-level")).toHaveTextContent("Artists");
  expect(within(tree).getAllByTestId("tree-jump")).toHaveLength(2);

  expect(cycle).toHaveTextContent("Expand: Albums");
  fireEvent.click(cycle);
  expect(within(tree).getByTestId("tree-level")).toHaveTextContent("Albums");
  expect(within(tree).getAllByTestId("tree-file")).toHaveLength(3);

  expect(cycle).toHaveTextContent("Expand: All files");
  fireEvent.click(cycle);
  expect(within(tree).getByTestId("tree-level")).toHaveTextContent("All files");
  expect(within(tree).getAllByTestId("tree-file")).toHaveLength(5);

  expect(cycle).toHaveTextContent("Collapse all");
  fireEvent.click(cycle);
  expect(within(tree).getByTestId("tree-level")).toHaveTextContent("Collapsed");
  expect(within(tree).queryAllByTestId("tree-file")).toHaveLength(0);
});

test("LIBRARY_MOVE_20 pending library rename shows badge, warning, collapsed moves, carry and yellow submit", async () => {
  const moves = Array.from({ length: 6 }, (_, i) => ({
    album_id: `album:${String(i + 10)}`,
    label: `A & B - Old ${String(i + 1)}`,
    src_dir: `/music/A & B/Old ${String(i + 1)}`,
    dst_dir: `/music/A and B/Old ${String(i + 1)}`,
    files: 4,
  }));
  const cs: S["ChangeSet"] = {
    ...changeset(),
    album: { scope: "album", id: "album:1" },
    variant_renames: [
      {
        review_id: "r1",
        variant_step_id: "artist-variants",
        move_step_id: "into-library",
        field: "albumartist",
        old: "A & B",
        new: "A and B",
        album_ids: moves.map((m) => m.album_id),
        albums: moves.map((m) => m.label),
        moves,
        move_problems: [],
        carry: [
          { kind: "remember", file: "artist-genres.yaml", count: 3 },
          { kind: "known_name", count: 0 },
        ],
        spelling_changed: false,
        current_value: "A and B",
      },
    ],
  };
  const { calls } = mockApi({
    "GET /api/profiles": () => PROFILES,
    "GET /api/review": () => [queueItem(cs)],
    "POST /api/changesets/cs1/decision": () => ({ job_id: "j1" }),
  });
  renderApp("/review?profile=main");
  const card = await screen.findByTestId("file-changeset");
  expect(within(card).getByTestId("move-rename-badge")).toHaveTextContent(
    "renames library · 6 folder(s)",
  );
  const warning = within(card).getByTestId("move-rename-warning");
  expect(warning).toHaveTextContent(
    "Accepting will rename 6 existing library album(s): “A & B” → “A and B”",
  );
  expect(within(warning).getByTestId("move-rename-albums")).toHaveTextContent("A & B - Old 1");
  expect(within(warning).getByTestId("move-rename-carry")).toHaveTextContent(
    "artist-genres.yaml: 3 remembered decisions; known artist name",
  );
  // >5 moves collapsed initially
  expect(within(warning).getAllByRole("listitem")).toHaveLength(5);
  fireEvent.click(within(warning).getByTestId("variant-moves-toggle"));
  expect(within(warning).getAllByRole("listitem")).toHaveLength(6);

  const item = card.closest<HTMLElement>('[data-testid="queue-item"]') as HTMLElement;
  const submit = within(item).getByRole("button", {
    name: "Move album & rename 6 library album(s)",
  });
  expect(submit).toBeEnabled();
  fireEvent.click(submit);
  await waitFor(() => {
    expect(calls.some((c: Call) => c.path === "/api/changesets/cs1/decision")).toBe(true);
  });
});

test("LIBRARY_MOVE_20a rename-only card has no files, folders or tree; submit reads Rename N", async () => {
  const cs: S["ChangeSet"] = {
    ...changeset(),
    files: [],
    album: { scope: "album", id: "album:1" },
    variant_renames: [
      {
        review_id: "r1",
        variant_step_id: "artist-variants",
        move_step_id: "into-library",
        field: "albumartist",
        old: "A & B",
        new: "A and B",
        album_ids: ["album:10"],
        albums: ["A & B - Old"],
        moves: [],
        move_problems: [],
        carry: [],
        spelling_changed: false,
        current_value: "A and B",
      },
    ],
  };
  mockApi({
    "GET /api/profiles": () => PROFILES,
    "GET /api/review": () => [queueItem(cs)],
  });
  renderApp("/review?profile=main");
  const card = await screen.findByTestId("file-changeset");
  expect(within(card).queryByTestId("old-folder")).toBeNull();
  expect(within(card).queryByTestId("destination-tree")).toBeNull();
  expect(within(card).getByTestId("move-rename-warning")).toBeInTheDocument();
  const item = card.closest<HTMLElement>('[data-testid="queue-item"]') as HTMLElement;
  expect(within(item).getByRole("button", { name: "Rename 1 library album(s)" })).toBeEnabled();
});

test("LIBRARY_MOVE_20 spelling changed offers Back to variant step; move problems disable accept", async () => {
  const cs: S["ChangeSet"] = {
    ...changeset(),
    album: { scope: "album", id: "album:1" },
    variant_renames: [
      {
        review_id: "r1",
        variant_step_id: "artist-variants",
        move_step_id: "into-library",
        field: "albumartist",
        old: "A & B",
        new: "A and B",
        album_ids: ["album:10"],
        albums: ["A & B - Old"],
        moves: [],
        move_problems: ["A & B - Old: outside the library folder (/elsewhere/Old)"],
        carry: [],
        spelling_changed: true,
        current_value: "Collaboration",
      },
    ],
  };
  const { calls } = mockApi({
    "GET /api/profiles": () => PROFILES,
    "GET /api/review": () => [queueItem(cs)],
    [`POST /api/runs/${RUN}/lanes/album%3A1/reopen`]: () => ({ job_id: "j-reopen" }),
  });
  renderApp("/review?profile=main");
  const card = await screen.findByTestId("file-changeset");
  expect(within(card).getByTestId("move-rename-spelling-changed")).toHaveTextContent(
    "This album’s albumartist changed since artist-variants (now “Collaboration”, queued rename keeps “A and B”).",
  );
  expect(within(card).getByTestId("move-rename-problems")).toHaveTextContent(
    "outside the library folder",
  );
  const item = card.closest<HTMLElement>('[data-testid="queue-item"]') as HTMLElement;
  expect(
    within(item).getByRole("button", { name: "Move album & rename 1 library album(s)" }),
  ).toBeDisabled();

  fireEvent.click(within(card).getByTestId("move-rename-back"));
  await waitFor(() => {
    const reopenCalls = calls.filter(
      (c: Call) => c.path === `/api/runs/${RUN}/lanes/album%3A1/reopen`,
    );
    expect(reopenCalls.map((c) => c.body)).toEqual([
      { to_step: "artist-variants", workflow: "stored" },
    ]);
  });
});

test("LIBRARY_MOVE_20 bulk Move all skips albums carrying a pending library rename", async () => {
  const plain: S["ChangeSet"] = { ...changeset(), id: "cs1" };
  const renaming: S["ChangeSet"] = {
    ...changeset(),
    id: "cs2",
    variant_renames: [
      {
        review_id: "r1",
        variant_step_id: "artist-variants",
        move_step_id: "into-library",
        field: "albumartist",
        old: "A & B",
        new: "A and B",
        album_ids: ["album:10"],
        albums: ["A & B - Old"],
        moves: [],
        move_problems: [],
        carry: [],
        spelling_changed: false,
        current_value: "A and B",
      },
    ],
  };
  const { calls } = mockApi({
    "GET /api/profiles": () => PROFILES,
    "GET /api/review": () => [queueItem(plain), queueItem(renaming)],
    "POST /api/changesets/cs1/decision": () => ({ job_id: "j1" }),
    "POST /api/changesets/cs2/decision": () => ({ job_id: "j2" }),
  });
  renderApp("/review?profile=main");
  fireEvent.click(await screen.findByRole("button", { name: "Move all 1 (1 rename library)" }));
  expect(await screen.findByTestId("bulk-confirm")).toHaveTextContent(
    "1 album carrying a library rename is skipped and must be confirmed individually.",
  );
  fireEvent.click(screen.getByRole("button", { name: "Move 1" }));
  await waitFor(() => {
    expect(calls.filter((c) => c.method === "POST").map((c) => c.path)).toEqual([
      "/api/changesets/cs1/decision",
    ]);
  });
});

function editionCard(problems: string[]): S["ChangeSet"] {
  return {
    ...changeset(),
    album: { scope: "album", id: "album:1" },
    edition_renames: [
      {
        review_id: "e1",
        album_id: "album:9",
        label: "The Beatles - Abbey Road",
        old: "Abbey Road",
        new: "Abbey Road (1987 CD)",
        current: "Abbey Road",
        src_dir: "/music/Beatles, The/Abbey Road",
        dst_dir: "/music/Beatles, The/Abbey Road (1987 CD)",
        ai: true,
        problems,
      },
    ],
  };
}

test("EDITION_RENAMES_7 the move card shows the badge, old and new title and folder", async () => {
  const { calls } = mockApi({
    "GET /api/profiles": () => PROFILES,
    "GET /api/review": () => [queueItem(editionCard([]))],
    "POST /api/changesets/cs1/decision": () => ({ job_id: "j1" }),
  });
  renderApp("/review?profile=main");
  const card = await screen.findByTestId("file-changeset");
  expect(within(card).getByTestId("move-rename-badge")).toHaveTextContent(
    "renames library · 1 folder(s)",
  );
  const warning = within(card).getByTestId("edition-rename-warning");
  expect(warning).toHaveTextContent(
    "The Beatles - Abbey Road: “Abbey Road” → “Abbey Road (1987 CD)” (AI suggestion)",
  );
  expect(warning).toHaveTextContent(
    "/music/Beatles, The/Abbey Road → /music/Beatles, The/Abbey Road (1987 CD)",
  );
  expect(within(warning).getByTestId("edition-rename-replan")).toHaveTextContent(
    "this album’s move is planned again, so its folder can still change",
  );
  const item = card.closest<HTMLElement>('[data-testid="queue-item"]') as HTMLElement;
  const submit = within(item).getByRole("button", {
    name: "Move album & rename 1 library album(s)",
  });
  fireEvent.click(submit);
  await waitFor(() => {
    expect(calls.some((c: Call) => c.path === "/api/changesets/cs1/decision")).toBe(true);
  });
});

test("EDITION_RENAMES_7 a named problem disables accepting the move", async () => {
  const problem = "The Beatles - Abbey Road is in an unfinished run";
  mockApi({
    "GET /api/profiles": () => PROFILES,
    "GET /api/review": () => [queueItem(editionCard([problem]))],
  });
  renderApp("/review?profile=main");
  const card = await screen.findByTestId("file-changeset");
  expect(within(card).getByTestId("edition-rename-problems")).toHaveTextContent(problem);
  const item = card.closest<HTMLElement>('[data-testid="queue-item"]') as HTMLElement;
  expect(
    within(item).getByRole("button", { name: "Move album & rename 1 library album(s)" }),
  ).toBeDisabled();
});

test("EDITION_RENAMES_7 a rename-only card says the album may still move", async () => {
  mockApi({
    "GET /api/profiles": () => PROFILES,
    "GET /api/review": () => [queueItem({ ...editionCard([]), files: [] })],
  });
  renderApp("/review?profile=main");
  const card = await screen.findByTestId("file-changeset");
  expect(within(card).getByTestId("already-in-place")).toHaveTextContent(
    "Already in place for now; it may still move once the library albums are renamed.",
  );
});
