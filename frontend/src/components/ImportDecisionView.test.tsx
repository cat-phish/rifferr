import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { expect, test } from "vitest";
import type { components } from "../api/schema";
import { type Call, err, FakeEventSource, mockApi, renderApp } from "../test-utils";
import { minutesSeconds } from "../lib/format";
import { distancePercent } from "./ImportDecisionView";
import { idLabel, parseIds } from "./ImportSearch";

type S = components["schemas"];
const PROFILES = [{ name: "main", backend: "beets", vars: [], secrets: [], error: null }];
const T0 = "2026-11-13T12:00:00Z";
const RUN = "01BBBBBBBBBBBBBBBBBBBBBBBB";

function candidate(id: string, distance: number, over: Partial<S["ImportCandidate"]> = {}) {
  return {
    id,
    source: "MusicBrainz",
    artist: "Band",
    album: `Live ${id}`,
    year: 2001,
    country: "XE",
    label: "Label",
    catalognum: "CAT-1",
    media: "CD",
    tracks: 2,
    distance,
    penalties: [],
    mapping: [
      { item: "/in/Live/01.flac", title_before: "one", title_after: "One", track: 1, length: 61 },
      { item: "/in/Live/02.flac", title_before: "Two", title_after: "Two", track: 2, length: 125 },
    ],
    missing: [],
    unmatched: [],
    url: `https://musicbrainz.org/release/${id}`,
    ...over,
  } satisfies S["ImportCandidate"];
}

function decision(over: Partial<S["ImportDecision"]> = {}): S["ImportDecision"] {
  return {
    id: "d1",
    profile: "main",
    run_id: RUN,
    step_id: "import",
    kind: "match",
    path: "/in/Live",
    fingerprint: "fp",
    items: [{ path: "/in/Live/01.flac", length: 61, tags: { title: "one", track: 1 } }],
    candidates: [
      candidate("c2", 0.4),
      candidate("c1", 0.125, { missing: ["Three"], penalties: ["missing_tracks", "year"] }),
    ],
    match_thresholds: { strong: 0.04, medium: 0.25 },
    duplicates: [],
    options: {},
    set_fields: {},
    state: "pending",
    error: null,
    created_at: T0,
    deadline: null,
    on_timeout: "skip",
    action: null,
    candidate_id: null,
    decided_by: null,
    decided_at: null,
    note: null,
    album_id: null,
    ...over,
  };
}

const importItem = (d: S["ImportDecision"] = decision()): S["QueueItem"] => ({
  busy: false,
  kind: "import",
  id: d.id,
  profile: "main",
  run_id: d.run_id,
  workflow: "imports",
  step_id: d.step_id,
  created_at: T0,
  import_decision: d,
});

function setup(d: S["ImportDecision"], extra: Record<string, (call: Call) => unknown> = {}) {
  return mockApi({
    "GET /api/profiles": () => PROFILES,
    "GET /api/review": () => [importItem(d)],
    "POST /api/imports/d1/decision": () => ({ job_id: "j1" }),
    "POST /api/imports/d1/lookup": () => ({ job_id: "j2" }),
    ...extra,
  });
}

const bodies = (calls: Call[], path: string) =>
  calls.filter((c) => c.method === "POST" && c.path === path).map((c) => c.body);

test("IMPORT_UI_15 helpers", () => {
  expect(distancePercent(0.125)).toBe("12.5 %");
  expect(minutesSeconds(125)).toBe("2:05");
  expect(minutesSeconds(3725)).toBe("62:05");
  expect(minutesSeconds(null)).toBe("");
  expect(parseIds(" a, b\nc ")).toEqual(["a", "b", "c"]);
});

test("IMPORT_UI_9 search by ID shows the release ID a pasted URL stands for", () => {
  expect(idLabel("https://www.discogs.com/release/29389726-Various-Oi-Aint-Dead-Volume-8")).toBe(
    "Discogs 29389726",
  );
  expect(idLabel("https://www.discogs.com/de/release/249504")).toBe("Discogs 249504");
  const mbid = "c106150c-9beb-4d21-80b1-47ac68dd5b1b";
  expect(idLabel(`https://musicbrainz.org/release/${mbid}`)).toBe(`MusicBrainz ${mbid}`);
  expect(idLabel(mbid)).toBe(`MusicBrainz ${mbid}`);
  expect(idLabel("29389726")).toBeNull(); // bare number: the source is unknown
  expect(idLabel("https://example.com/x")).toBeNull();
});

test("IMPORT_UI_15 candidates best first, track table, import this match", async () => {
  const { calls } = setup(decision());
  renderApp("/review?profile=main");
  const card = await screen.findByTestId("queue-item");
  expect(within(card).getByTestId("import-path")).toHaveTextContent("/in/Live");
  // The folder's files are collapsed by default (UI-REFRESH-9).
  expect(within(card).queryByTestId("import-items")).toBeNull();
  fireEvent.click(within(card).getByRole("button", { name: "Show the folder's 1 file" }));
  expect(within(card).getByTestId("import-items")).toHaveTextContent("one");
  const listed = within(card).getAllByTestId("candidate");
  expect(listed.map((c) => c.dataset.candidate)).toEqual(["c1", "c2"]);
  // Similarity colored by the profile's thresholds (UI-REFRESH-6), penalties (-7).
  expect(listed[0]).toHaveTextContent("similarity 87.5 %");
  expect(listed[0]?.querySelector("[data-token]")).toHaveAttribute("data-token", "warning");
  expect(listed[1]?.querySelector("[data-token]")).toHaveAttribute("data-token", "danger");
  expect(within(listed[0] as HTMLElement).getByTestId("penalties")).toHaveTextContent(
    "missing tracks, year",
  );
  expect(listed[0]).toHaveTextContent("MusicBrainz · 2001 · XE · Label · CAT-1 · CD · 2 tracks");
  expect(within(card).getAllByRole("link", { name: "open on MusicBrainz" })[0]).toHaveAttribute(
    "href",
    "https://musicbrainz.org/release/c1",
  );
  const tracks = within(card).getByTestId("track-table");
  expect(tracks).toHaveTextContent("One");
  expect(tracks).toHaveTextContent("1:01");
  expect(within(card).getByTestId("missing-tracks")).toHaveTextContent("Three");
  fireEvent.click(within(card).getByRole("radio", { name: /Live c2/ }));
  expect(within(card).queryByTestId("missing-tracks")).not.toBeInTheDocument();
  // A changed title is marked, a matching one dimmed (UI-REFRESH-8).
  const rows = within(tracks).getAllByTestId("track");
  expect(rows[0]).toHaveAttribute("data-changed", "true");
  expect(rows[1]).not.toHaveAttribute("data-changed");
  fireEvent.click(within(card).getByRole("button", { name: "Add note" }));
  fireEvent.change(within(card).getByLabelText("Note (optional)"), { target: { value: "ok" } });
  fireEvent.click(within(card).getByRole("button", { name: "Import this match" }));
  // Decided: the item leaves the waiting list at once (UI-REFRESH-20).
  await waitFor(() => {
    expect(card).not.toBeInTheDocument();
  });
  expect(bodies(calls, "/api/imports/d1/decision")).toEqual([
    { action: "candidate", candidate_id: "c2", note: "ok" },
  ]);
});

test("IMPORT_UI_15 import as-is and skip", async () => {
  const { calls } = setup(decision());
  renderApp("/review?profile=main");
  const card = await screen.findByTestId("queue-item");
  fireEvent.click(within(card).getByRole("button", { name: "Skip" }));
  // Decided: the item leaves the waiting list at once (UI-REFRESH-20).
  await waitFor(() => {
    expect(card).not.toBeInTheDocument();
  });
  expect(bodies(calls, "/api/imports/d1/decision")).toEqual([
    { action: "skip", candidate_id: null, note: null },
  ]);
});

test("IMPORT_UI_15 search by ID and by artist and album", async () => {
  const { calls } = setup(decision({ candidates: [] }));
  renderApp("/review?profile=main");
  const card = await screen.findByTestId("queue-item");
  expect(within(card).getByTestId("no-candidates")).toBeInTheDocument();
  expect(within(card).getByRole("button", { name: "Import this match" })).toBeDisabled();
  expect(within(card).getByRole("link", { name: "search_ids" })).toHaveAttribute(
    "href",
    expect.stringContaining("search-ids"),
  );
  fireEvent.change(within(card).getByPlaceholderText("release ID or URL"), {
    target: { value: "mb-1, mb-2" },
  });
  fireEvent.click(within(card).getByRole("button", { name: "Search by ID" }));
  expect(await within(card).findByTestId("lookup-sent")).toBeInTheDocument();
  fireEvent.change(within(card).getByLabelText("Artist"), { target: { value: " Band " } });
  fireEvent.click(within(card).getByRole("button", { name: "Search by artist and album" }));
  await waitFor(() => {
    expect(bodies(calls, "/api/imports/d1/lookup")).toEqual([
      { ids: ["mb-1", "mb-2"] },
      { artist: "Band" },
    ]);
  });
  fireEvent.click(within(card).getByRole("button", { name: "Import as-is" }));
  await waitFor(() => {
    expect(bodies(calls, "/api/imports/d1/decision")).toEqual([
      { action: "asis", candidate_id: null, note: null },
    ]);
  });
});

test("IMPORT_UI_20 no metadata source says why there are no candidates", async () => {
  const problem = "beets has no metadata source plugin loaded <b>x</b>";
  setup(decision({ candidates: [], lookup_problem: problem }));
  renderApp("/review?profile=main");
  const card = await screen.findByTestId("queue-item");
  expect(within(card).getByTestId("lookup-problem")).toHaveTextContent(problem);
  expect(within(card).queryByTestId("no-candidates")).not.toBeInTheDocument();
  expect(within(card).getByRole("button", { name: "Import as-is" })).toBeEnabled();
});

test("IMPORT_UI_15 an error shows with look up again", async () => {
  const { calls } = setup(decision({ error: "the folder changed; look it up again" }), {
    "POST /api/imports/d1/decision": () => err(409, "busy", "being worked on"),
  });
  renderApp("/review?profile=main");
  const card = await screen.findByTestId("queue-item");
  expect(within(card).getByTestId("import-error")).toHaveTextContent("the folder changed");
  fireEvent.click(within(card).getByRole("button", { name: "Look up again" }));
  await waitFor(() => {
    expect(bodies(calls, "/api/imports/d1/lookup")).toEqual([{}]);
  });
  fireEvent.click(within(card).getByRole("button", { name: "Skip" }));
  expect(await within(card).findByText("being worked on")).toBeInTheDocument();
});

test("IMPORT_UI_15 a duplicate shows the existing album and the four choices", async () => {
  const dup = decision({
    kind: "duplicate",
    candidates: [candidate("c1", 0.05)],
    duplicates: [
      { id: "a9", path: "/music/Band/Live", fields: { albumartist: "Band", album: "Live" } },
    ],
    deadline: "2026-11-20T12:00:00Z",
    on_timeout: "asis",
  });
  const { calls } = setup(dup);
  renderApp("/review?profile=main");
  const card = await screen.findByTestId("queue-item");
  expect(within(card).getByText("Duplicate album")).toBeInTheDocument();
  expect(within(card).getByTestId("duplicates")).toHaveTextContent("Band - Live");
  expect(within(card).getByTestId("deadline")).toHaveTextContent("it will skip automatically");
  for (const name of ["Skip", "Keep both", "Remove old", "Merge"]) {
    expect(within(card).getByRole("button", { name })).toBeInTheDocument();
  }
  expect(within(card).queryByRole("button", { name: "Import as-is" })).not.toBeInTheDocument();
  fireEvent.click(within(card).getByRole("button", { name: "Keep both" }));
  await waitFor(() => {
    expect(bodies(calls, "/api/imports/d1/decision")).toEqual([
      { action: "keep", candidate_id: null, note: null },
    ]);
  });
});

test("UI_REFRESH_6_no_thresholds_means_an_uncolored_badge", async () => {
  setup(decision({ match_thresholds: null }));
  renderApp("/review?profile=main");
  const card = await screen.findByTestId("queue-item");
  const first = within(card).getAllByTestId("candidate")[0] as HTMLElement;
  expect(first.querySelector("[data-token]")).toHaveAttribute("data-token", "none");
});

test("UI_REFRESH_7_penalties_UI_REFRESH_8_tracks_UI_REFRESH_9_layout", async () => {
  setup(decision());
  renderApp("/review?profile=main");
  const card = await screen.findByTestId("queue-item");
  const best = within(card).getAllByTestId("candidate")[0] as HTMLElement;
  expect(within(best).getByTestId("penalties").textContent).toContain("missing tracks");
  // -8: missing tracks are a warning, with a word and a sign, not only a color.
  expect(within(card).getByTestId("missing-tracks")).toHaveTextContent("⚠ Missing tracks");
  // -9: candidates and tracks are two columns of one grid; the files start collapsed.
  const tracks = within(card).getByTestId("track-table");
  expect(tracks.closest(".mantine-Grid-col")).not.toBe(best.closest(".mantine-Grid-col"));
  expect(within(card).queryByTestId("import-items")).toBeNull();
});

test("UI_REFRESH_18_album_fields_beets_compares_now_and_candidate", async () => {
  const c = candidate("c1", 0.1, {
    penalties: ["country", "media"],
    fields: [
      { field: "country", current: "US", candidate: "XE", penalized: true },
      { field: "media", current: null, candidate: "Vinyl", penalized: true },
      { field: "data_source", current: null, candidate: "Discogs", penalized: false },
    ],
  });
  setup(decision({ candidates: [c] }));
  renderApp("/review?profile=main");
  const card = await screen.findByTestId("queue-item");
  const rows = within(card).getAllByTestId("album-field");
  expect(rows.map((r) => r.dataset.field)).toEqual(["country", "media", "data_source"]);
  expect(rows[0]).toHaveAttribute("data-penalized", "true");
  expect(rows[0]).toHaveTextContent("⚠ country");
  expect(rows[0]).toHaveTextContent("US");
  expect(rows[0]).toHaveTextContent("XE");
  expect(rows[1]).toHaveTextContent("—");
  expect(rows[2]).toHaveTextContent("data source");
  expect(rows[2]).not.toHaveAttribute("data-penalized");
  // The chosen candidate's similarity sits above the comparison.
  const match = within(card).getByTestId("chosen-match");
  expect(match).toHaveTextContent("similarity 90.0 %");
  expect(within(card).getByTestId("track-table").firstElementChild).toBe(match);
});

test("UI_REFRESH_19_track_penalties_show_index_length_and_the_rest", async () => {
  const c = candidate("c1", 0.1, {
    mapping: [
      {
        item: "/in/Live/01.flac",
        title_before: "One",
        title_after: "One",
        track: 2,
        track_before: 1,
        length: 300,
        length_before: 61,
        penalties: ["track_index", "track_length", "track_id"],
      },
    ],
  });
  setup(decision({ candidates: [c] }));
  renderApp("/review?profile=main");
  const card = await screen.findByTestId("queue-item");
  const row = within(card).getByTestId("track");
  expect(row).toHaveAttribute("data-changed", "true"); // same title, still different
  expect(row.querySelector('[data-seg="removed"]')).toHaveTextContent("1");
  expect(within(row).getByTestId("track-length")).toHaveTextContent("⚠ 1:01 → 5:00");
  expect(within(row).getByTestId("track-penalties")).toHaveTextContent("track id");
});

test("IMPORT_UI_22 remove old asks first and names the albums it deletes", async () => {
  const dup = decision({
    kind: "duplicate",
    candidates: [candidate("c1", 0.05)],
    duplicates: [
      { id: "a9", path: "/music/Band/Live", fields: { albumartist: "Band", album: "Live" } },
    ],
  });
  const { calls } = setup(dup);
  renderApp("/review?profile=main");
  const card = await screen.findByTestId("queue-item");
  fireEvent.click(within(card).getByRole("button", { name: "Remove old" }));
  const dialog = await screen.findByTestId("confirm-remove");
  expect(dialog).toHaveTextContent("permanently deletes its files");
  expect(dialog).toHaveTextContent("/music/Band/Live");
  expect(bodies(calls, "/api/imports/d1/decision")).toEqual([]);
  fireEvent.click(within(dialog).getByRole("button", { name: "Cancel" }));
  await waitFor(() => {
    expect(screen.queryByTestId("confirm-remove")).not.toBeInTheDocument();
  });
  expect(bodies(calls, "/api/imports/d1/decision")).toEqual([]);
  fireEvent.click(within(card).getByRole("button", { name: "Remove old" }));
  fireEvent.click(await screen.findByRole("button", { name: "Delete old files and import" }));
  await waitFor(() => {
    expect(bodies(calls, "/api/imports/d1/decision")).toEqual([
      { action: "remove", candidate_id: null, note: null },
    ]);
  });
});

function editionDuplicate(edition: Partial<S["EditionVerdict"]>) {
  return decision({
    kind: "duplicate",
    candidates: [candidate("c1", 0.05)],
    duplicates: [
      { id: "a9", path: "/music/Band/Live", fields: { albumartist: "Band", album: "Live" } },
    ],
    edition: {
      copies: [
        {
          copy: "new",
          distinguishing: [
            { signal: "vinyl", label: "Vinyl", priority: 30, evidence: "vinyl_txt: 1" },
          ],
          shared: [],
          label: "Vinyl",
          suffix: " (Vinyl)",
          notes: [],
        },
        { copy: "a9", distinguishing: [], shared: [], label: null, suffix: null, notes: [] },
      ],
      sure: true,
      ai_available: true,
      ...edition,
    },
  });
}

test("EDITION_COMPARE_10 panel shows signals, prefilled suffixes, and keep sends them", async () => {
  const { calls } = setup(editionDuplicate({}));
  renderApp("/review?profile=main");
  const panel = await screen.findByTestId("edition-panel");
  expect(within(panel).getByTestId("edition-sure")).toBeInTheDocument();
  expect(within(panel).getByTestId("edition-copy-new")).toHaveTextContent("Vinyl: vinyl_txt: 1");
  const newSuffix = within(panel).getByRole("textbox", { name: /New folder/ });
  expect(newSuffix).toHaveValue(" (Vinyl)");
  const oldSuffix = within(panel).getByRole("textbox", { name: /Band - Live/ });
  fireEvent.change(oldSuffix, { target: { value: " (CD)" } });
  fireEvent.click(screen.getByRole("button", { name: "Keep both" }));
  await waitFor(() => {
    expect(bodies(calls, "/api/imports/d1/decision")).toEqual([
      {
        action: "keep",
        candidate_id: null,
        note: null,
        suffixes: { new: " (Vinyl)", a9: " (CD)" },
      },
    ]);
  });
});

test("EDITION_RENAMES_4 keep sends an emptied suffix box too", async () => {
  const { calls } = setup(editionDuplicate({}));
  renderApp("/review?profile=main");
  const panel = await screen.findByTestId("edition-panel");
  fireEvent.change(within(panel).getByRole("textbox", { name: /New folder/ }), {
    target: { value: "" },
  });
  fireEvent.click(screen.getByRole("button", { name: "Keep both" }));
  await waitFor(() => {
    expect(bodies(calls, "/api/imports/d1/decision")).toEqual([
      { action: "keep", candidate_id: null, note: null, suffixes: { new: "", a9: "" } },
    ]);
  });
});

test("EDITION_RENAMES_4 keep without an Edition panel sends no suffixes", async () => {
  const { calls } = setup({ ...editionDuplicate({}), edition: null });
  renderApp("/review?profile=main");
  fireEvent.click(await screen.findByRole("button", { name: "Keep both" }));
  expect(screen.queryByTestId("edition-panel")).not.toBeInTheDocument();
  await waitFor(() => {
    expect(bodies(calls, "/api/imports/d1/decision")).toEqual([
      { action: "keep", candidate_id: null, note: null },
    ]);
  });
});

test("EDITION_COMPARE_10 unsure verdict, AI answer prefills, Ask AI posts", async () => {
  const d = editionDuplicate({
    sure: false,
    reason: "no signal tells the copies apart",
    ai: [
      {
        copy: "new",
        label: "Deluxe Edition",
        suffix: " (Deluxe Edition)",
        confidence: 0.7,
        reason: "14 tracks",
      },
    ],
  });
  const { calls } = setup(d, { "POST /api/imports/d1/edition": () => ({ job_id: "j3" }) });
  renderApp("/review?profile=main");
  const panel = await screen.findByTestId("edition-panel");
  expect(within(panel).getByTestId("edition-unsure")).toHaveTextContent("no signal tells");
  expect(within(panel).getByTestId("edition-ai-answer")).toHaveTextContent(
    "Deluxe Edition: 14 tracks",
  );
  expect(within(panel).getByRole("textbox", { name: /New folder/ })).toHaveValue(
    " (Deluxe Edition)",
  );
  fireEvent.click(within(panel).getByRole("button", { name: "Ask AI again" }));
  await waitFor(() => {
    expect(bodies(calls, "/api/imports/d1/edition")).toEqual([{ source: "ai" }]);
  });
  fireEvent.click(screen.getByRole("button", { name: "Skip" }));
  await waitFor(() => {
    expect(bodies(calls, "/api/imports/d1/decision")).toEqual([
      { action: "skip", candidate_id: null, note: null },
    ]);
  });
});

test("EDITION_COMPARE_10 no rules: no panel; no AI: no Ask AI; rules error shown", async () => {
  setup(editionDuplicate({ ai_available: false, error: "rules/editions.yaml: bad", copies: [] }));
  renderApp("/review?profile=main");
  const panel = await screen.findByTestId("edition-panel");
  expect(within(panel).getByTestId("edition-error")).toHaveTextContent("bad");
  expect(within(panel).queryByRole("button", { name: /Ask AI/ })).not.toBeInTheDocument();
});

test("EDITION_COMPARE_6 a duplicate without a verdict shows no panel", async () => {
  setup({ ...editionDuplicate({}), edition: null });
  renderApp("/review?profile=main");
  await screen.findByTestId("duplicates");
  expect(screen.queryByTestId("edition-panel")).not.toBeInTheDocument();
});

test("UI_REFRESH_12a the track comparison shows every track, unfolded", async () => {
  const mapping = Array.from({ length: 12 }, (_, i) => ({
    item: `/in/Live/${String(i + 1)}.flac`,
    title_before: `t${String(i + 1)}`,
    title_after: `Track ${String(i + 1)}`,
    track: i + 1,
    length: 60,
  }));
  setup(decision({ candidates: [candidate("c1", 0.05, { tracks: 12, mapping })] }));
  renderApp("/review?profile=main");
  const tracks = within(await screen.findByTestId("queue-item")).getByTestId("track-table");
  expect(tracks).toHaveTextContent("Track 12");
  expect(within(tracks).queryByRole("button", { name: /Show all/ })).toBeNull();
});

test("IMPORT_EXTRAS_5 the card says where files the release doesn't list go", async () => {
  const extras = { unmatched: ["/in/Live/28 Bonus.flac", "/in/Live/29 Hidden.flac"] };
  setup(
    decision({
      candidates: [
        candidate("c1", 0.05, {
          ...extras,
          extras_as: [
            { item: "/in/Live/28 Bonus.flac", disc: 1, track: 3 },
            { item: "/in/Live/29 Hidden.flac", disc: 1, track: 4 },
          ],
        }),
        candidate("c2", 0.3, extras),
      ],
    }),
  );
  renderApp("/review?profile=main");
  const card = await screen.findByTestId("queue-item");
  const note = within(card).getByTestId("unmatched-files");
  expect(note).toHaveTextContent(
    "2 files aren't on this release: imported as tracks 3–4 with this release's album tags",
  );
  expect(note).toHaveTextContent("1-3. 28 Bonus.flac");
  // A candidate without numbers (an older lookup) keeps the plain warning.
  fireEvent.click(within(card).getByRole("radio", { name: /Live c2/ }));
  expect(within(card).getByTestId("unmatched-files")).toHaveTextContent(
    "Unmatched files (no track): 28 Bonus.flac, 29 Hidden.flac",
  );
});

test("IMPORT_UI_9 the lookup message ends when its job finishes", async () => {
  setup(decision());
  renderApp("/review?profile=main");
  const card = await screen.findByTestId("queue-item");
  fireEvent.change(within(card).getByPlaceholderText("release ID or URL"), {
    target: { value: "https://www.discogs.com/release/29389726-Various" },
  });
  fireEvent.click(within(card).getByRole("button", { name: "Search by ID" }));
  expect(await within(card).findByTestId("lookup-sent")).toHaveTextContent("Looking it up");
  const finished = (job: string, state: string, result: unknown, error: string | null = null) => {
    act(() => {
      FakeEventSource.last("/api/events").emit(
        "job.finished",
        {
          seq: 9,
          ts: T0,
          run_id: RUN,
          type: "job.finished",
          data: { job_id: job, kind: "import_lookup", state, error, result },
        },
        9,
      );
    });
  };
  finished("other", "succeeded", { candidates: 9, found: 9 }); // another decision's job
  expect(within(card).getByTestId("lookup-sent")).toHaveTextContent("Looking it up");
  finished("j2", "succeeded", { candidates: 3, found: 1 });
  expect(await within(card).findByTestId("lookup-sent")).toHaveTextContent(
    "Lookup finished: found 1 release.",
  );
});
