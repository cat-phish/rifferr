import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { expect, test } from "vitest";
import type { components } from "../api/schema";
import { type Call, err, mockApi, renderApp } from "../test-utils";

type S = components["schemas"];
const PROFILES = [{ name: "main", backend: "beets", vars: [], secrets: [], error: null }];
const T0 = "2026-11-23T12:00:00Z";
const RUN = "01BBBBBBBBBBBBBBBBBBBBBBBB";
const ALBUM = { scope: "album" as const, id: "album:1" };

function review(over: Partial<S["ChoiceReview"]> = {}): S["ChoiceReview"] {
  return {
    matched_all: false,
    grouped: true,
    matched_more: 0,
    tracks: 12,
    id: "c1",
    profile: "main",
    run_id: RUN,
    step_id: "album-kind",
    album_id: "album:1",
    label: "A & B - Split EP",
    message: null,
    shown: { albumartist: "A & B" },
    options: [
      {
        key: "o0",
        label: "Collaboration",
        actions: [],
        preview: [
          {
            target: ALBUM,
            field: "albumartist",
            before: "A & B",
            after: "Collaboration",
            deleted: false,
          },
        ],
        rule: false,
        from_ai: false,
        matched: 0,
        current: false,
        no_change: false,
        album_scope: true,
        remembered: 0,
      },
      {
        key: "o1",
        label: "Split",
        actions: [],
        preview: [
          { target: ALBUM, field: "albumartist", before: "A & B", after: "Split", deleted: false },
        ],
        rule: false,
        from_ai: false,
        matched: 0,
        current: false,
        no_change: false,
        album_scope: true,
        remembered: 0,
      },
    ],
    suggested: "o1",
    custom: [
      { field: "albumartist", kind: "text", value: "A & B" },
      { field: "albumartists", kind: "list", value: ["A", "B"] },
    ],
    known_name: "albumartist",
    known_name_value: "A & B",
    known_name_option: "Single artist",
    known_name_actions: [],
    learn: null,
    on_reject: "stop",
    state: "pending",
    created_at: T0,
    decided_by: null,
    decided_at: null,
    chosen: null,
    note: null,
    changeset_id: null,
    learned: null,
    group_default: false,
    ...over,
  };
}

function setup(r: S["ChoiceReview"], extra: Record<string, (call: Call) => unknown> = {}) {
  return mockApi({
    "GET /api/profiles": () => PROFILES,
    "GET /api/review": () => [
      {
        busy: false,
        kind: "choice",
        id: r.id,
        profile: "main",
        run_id: RUN,
        workflow: "foobar-style",
        step_id: r.step_id,
        created_at: T0,
        choice_review: r,
      } satisfies S["QueueItem"],
    ],
    "POST /api/choices/c1/decision": () => ({ job_id: "j1" }),
    ...extra,
  });
}

const bodies = (calls: Call[]) =>
  calls
    .filter((c) => c.method === "POST" && c.path === "/api/choices/c1/decision")
    .map((c) => c.body);

test("TAGS_CHOOSE_4 options with previews, the suggestion preselected", async () => {
  const { calls } = setup(review());
  renderApp("/review?profile=main");
  const card = await screen.findByTestId("choice-review");
  expect(within(card).getByTestId("choice-shown")).toHaveTextContent("albumartistA & B");
  const [collab, split] = within(card).getAllByTestId("choice-option");
  expect(collab).toHaveTextContent("Collaboration");
  expect(split).toHaveTextContent("suggested");
  expect(split).toHaveTextContent("albumartist: A & B → Split");
  expect(within(split as HTMLElement).getByRole("radio")).toBeChecked();
  fireEvent.click(within(collab as HTMLElement).getByRole("radio"));
  fireEvent.click(within(card).getByRole("button", { name: "Apply" }));
  await waitFor(() => {
    expect(bodies(calls)).toHaveLength(1);
  });
  expect(bodies(calls)).toEqual([
    { known_name: false, decision: "choose", option: "o0", note: null },
  ]);
});

test("TAGS_CHOOSE_4 custom sends only the fields the reviewer edited", async () => {
  const { calls } = setup(review({ suggested: null }));
  renderApp("/review?profile=main");
  const card = await screen.findByTestId("choice-review");
  fireEvent.click(within(within(card).getByTestId("choice-custom")).getByRole("radio"));
  fireEvent.change(within(card).getByLabelText("albumartist", { selector: "input" }), {
    target: { value: "Split" },
  });
  fireEvent.click(within(card).getByRole("button", { name: "Apply" }));
  await waitFor(() => {
    expect(bodies(calls)).toHaveLength(1);
  });
  expect(bodies(calls)).toEqual([
    {
      known_name: false,
      decision: "choose",
      option: "custom",
      values: { albumartist: "Split" },
      note: null,
    },
  ]);
});

test("TAGS_CHOOSE_4 custom starts list fields empty and text fields at their value", async () => {
  setup(review({ suggested: null }));
  renderApp("/review?profile=main");
  const card = await screen.findByTestId("choice-review");
  fireEvent.click(within(within(card).getByTestId("choice-custom")).getByRole("radio"));
  expect(within(card).getByLabelText("albumartist", { selector: "input" })).toHaveValue("A & B");
  expect(within(card).queryByText("A", { selector: ".mantine-Pill-label" })).toBeNull();
});

test("TAGS_CHOOSE_4 custom values survive switching to an option and back", async () => {
  const { calls } = setup(review());
  renderApp("/review?profile=main");
  const card = await screen.findByTestId("choice-review");
  const customRadio = within(within(card).getByTestId("choice-custom")).getByRole("radio");
  fireEvent.click(customRadio);
  fireEvent.change(within(card).getByLabelText("albumartist", { selector: "input" }), {
    target: { value: "X" },
  });
  fireEvent.click(
    within(within(card).getAllByTestId("choice-option")[0] as HTMLElement).getByRole("radio"),
  );
  fireEvent.click(customRadio);
  fireEvent.click(within(card).getByRole("button", { name: "Apply" }));
  await waitFor(() => {
    expect(bodies(calls)).toHaveLength(1);
  });
  expect(bodies(calls)[0]).toEqual(expect.objectContaining({ values: { albumartist: "X" } }));
});

test("TAGS_CHOOSE_4 offer_unchanged keeps the current option preselected; custom list empty", async () => {
  const options = review().options.map((o, i) =>
    i === 0 ? { ...o, current: true, no_change: true, preview: [] } : o,
  );
  setup(review({ suggested: "o0", options }));
  renderApp("/review?profile=main");
  const card = await screen.findByTestId("choice-review");
  const [current] = within(card).getAllByTestId("choice-option");
  expect(within(current as HTMLElement).getByRole("radio")).toBeChecked();
  fireEvent.click(within(within(card).getByTestId("choice-custom")).getByRole("radio"));
  expect(within(card).queryByText("A", { selector: ".mantine-Pill-label" })).toBeNull();
});

test.each([
  [{ original_year: 1979, year: 2020 }, "A & B - Split EP (1979)"],
  [{ year: 2020 }, "A & B - Split EP (2020)"],
  [{ original_year: null, year: null }, "A & B - Split EP"],
])("TAGS_CHOOSE_4 the album name shows the original year: %o", async (years, title) => {
  setup(review(years));
  renderApp("/review?profile=main");
  const card = await screen.findByTestId("choice-review");
  expect(within(card).getByTestId("choice-album")).toHaveTextContent(
    new RegExp(`^${title.replace(/[()]/g, "\\$&")}$`),
  );
});

test("FIELD_SUGGEST_5 TAGS_CHOOSE_4 a custom list field suggests known values while typing", async () => {
  setup(
    review({
      suggested: null,
      custom: [{ field: "genres", kind: "list", value: [], suggestions: ["Old saved value"] }],
    }),
    {
      "GET /api/profiles/main/library/values": () => ({
        rule_values: ["Punk", "Pop Punk"],
        values: ["Rock"],
      }),
    },
  );
  renderApp("/review?profile=main");
  const card = await screen.findByTestId("choice-review");
  fireEvent.click(within(within(card).getByTestId("choice-custom")).getByRole("radio"));
  const input = within(card)
    .getAllByLabelText("genres")
    .find((e) => e.tagName === "INPUT") as HTMLInputElement;
  fireEvent.focus(input);
  fireEvent.click(input);
  const options = await screen.findAllByRole("option");
  expect(options.map((o) => o.textContent)).toEqual(["Punk", "Pop Punk", "Rock"]);
});

test("TAGS_CHOOSE_13 the remembering option says so and is chosen like any other", async () => {
  const { calls } = setup(
    review({
      suggested: null,
      options: [
        {
          key: "o0",
          label: "One artist",
          actions: [],
          preview: [],
          remembers: "A & B",
          rule: false,
          from_ai: false,
          matched: 0,
          current: false,
          no_change: false,
          album_scope: false,
          remembered: 0,
        },
      ],
    }),
  );
  renderApp("/review?profile=main");
  const card = await screen.findByTestId("choice-review");
  expect(within(card).queryByRole("button", { name: "This is one artist" })).toBeNull();
  expect(within(card).getByTestId("choice-remembers")).toHaveTextContent(
    "Remembers “A & B” as one artist name",
  );
  fireEvent.click(within(within(card).getByTestId("choice-option")).getByRole("radio"));
  fireEvent.click(within(card).getByRole("button", { name: "Apply" }));
  await waitFor(() => {
    expect(bodies(calls)).toHaveLength(1);
  });
  expect(bodies(calls)).toEqual([
    { known_name: false, decision: "choose", option: "o0", note: null },
  ]);
});

test("TAGS_CHOOSE_6 skip, and errors show", async () => {
  const { calls } = setup(review({ known_name: null, known_name_value: null }), {
    "POST /api/choices/c1/decision": () => err(409, "busy", "being decided"),
  });
  renderApp("/review?profile=main");
  const card = await screen.findByTestId("choice-review");
  expect(within(card).queryByRole("button", { name: "This is one artist" })).toBeNull();
  fireEvent.click(within(card).getByRole("button", { name: "Skip" }));
  expect(await within(card).findByText(/being decided/)).toBeInTheDocument();
  expect(bodies(calls)).toEqual([{ known_name: false, decision: "skip", note: null }]);
});

test("SEARCH_LINKS_4 the card links search the artist, opening a new tab", async () => {
  setup(
    review({
      link_lists: ["artist"],
      artist: "GBH",
      album: "Punk Junkies",
      search_album: "Punk Junkies",
      search_link_groups: [
        {
          name: "artist",
          links: [
            { name: "Discogs", url: "https://www.discogs.com/search/?q={artist}&type=artist" },
            { name: "Mix", url: "https://x.example/?q={query}&c={catalognum}" },
          ],
        },
      ],
    }),
  );
  renderApp("/review?profile=main");
  const card = await screen.findByTestId("choice-review");
  const [discogs, mix] = within(card).getAllByTestId("search-link");
  expect(discogs).toHaveTextContent("Search Discogs");
  expect(discogs).toHaveAttribute("href", "https://www.discogs.com/search/?q=GBH&type=artist");
  expect(discogs).toHaveAttribute("target", "_blank");
  expect(discogs).toHaveAttribute("rel", "noopener noreferrer");
  expect(mix).toHaveAttribute("href", "https://x.example/?q=GBH%20Punk%20Junkies&c=");
});

test("REVIEW_POLISH_4 each link list gets its own labelled row", async () => {
  const discogs = (url: string) => [{ name: "Discogs", url }];
  setup(
    review({
      link_lists: ["artist", "release"],
      artist: "GBH",
      album: "Punk Junkies",
      search_album: "Punk Junkies",
      search_link_groups: [
        { name: "artist", links: discogs("https://d.example/artist?q={artist}") },
        { name: "release", links: discogs("https://d.example/release?q={query}") },
      ],
    }),
  );
  renderApp("/review?profile=main");
  const card = await screen.findByTestId("choice-review");
  const rows = within(card).getAllByTestId("search-links");
  expect(rows.map((r) => r.textContent)).toEqual([
    "Artist:Search Discogs",
    "Release:Search Discogs",
  ]);
  const hrefs = within(card)
    .getAllByTestId("search-link")
    .map((a) => a.getAttribute("href"));
  expect(hrefs).toEqual([
    "https://d.example/artist?q=GBH",
    "https://d.example/release?q=GBH%20Punk%20Junkies",
  ]);
});

test("SEARCH_LINKS_14 links search the server's search name, not the album tag", async () => {
  setup(
    review({
      link_lists: ["release"],
      artist: "GBH",
      album: "Punk Junkies (Vinyl)",
      search_album: "Punk Junkies",
      search_link_groups: [
        { name: "release", links: [{ name: "D", url: "https://d.example/?q={query}&a={album}" }] },
      ],
    }),
  );
  renderApp("/review?profile=main");
  const card = await screen.findByTestId("choice-review");
  expect(within(card).getByTestId("search-link")).toHaveAttribute(
    "href",
    "https://d.example/?q=GBH%20Punk%20Junkies&a=Punk%20Junkies",
  );
});

test("SEARCH_LINKS_4 no links without a list", async () => {
  setup(review());
  renderApp("/review?profile=main");
  const card = await screen.findByTestId("choice-review");
  expect(within(card).queryByTestId("search-links")).toBeNull();
});

test("CHOICE_MEMORY_1 and CHOICE_MEMORY_5 current and remembered options are marked", async () => {
  const [collab, split] = review().options as [S["ChoiceOffer"], S["ChoiceOffer"]];
  setup(
    review({
      options: [
        { ...collab, current: true, preview: [] },
        { ...split, remembered: 4 },
      ],
      remember: { file: "kinds.yaml", by: "albumartist", value: "A & B", total: 5 },
    }),
  );
  renderApp("/review?profile=main");
  const card = await screen.findByTestId("choice-review");
  const [first, second] = within(card).getAllByTestId("choice-option") as [
    HTMLElement,
    HTMLElement,
  ];
  expect(within(first).getByTestId("choice-current")).toHaveTextContent("current");
  expect(within(first).queryByTestId("choice-remembered")).toBeNull();
  expect(within(second).getByTestId("choice-remembered")).toHaveTextContent("remembered 4 of 5");
  expect(within(second).queryByTestId("choice-current")).toBeNull();
});

const VARIANT = {
  actions: [],
  preview: [],
  rule: false,
  from_ai: false,
  matched: 0,
  current: false,
  no_change: false,
  album_scope: false,
  remembered: 0,
};

test("ARTIST_VARIANTS_12b rename shows the moves; one that can't move is disabled", async () => {
  setup(
    review({
      known_name: null,
      known_name_value: null,
      known_name_option: null,
      custom: [],
      suggested: null,
      options: [
        {
          ...VARIANT,
          key: "v0",
          label: "Keep A and B, rename 1 album(s)",
          variant: {
            kind: "rename",
            field: "albumartist",
            scope: "album",
            old: "A & B",
            new: "A and B",
            matched_by: "key",
            album_ids: ["album:7"],
            albums: ["A & B - Old"],
            moves: [
              {
                album_id: "album:7",
                label: "A & B - Old",
                src_dir: "/m/A & B/Old",
                dst_dir: "/m/A and B/Old",
                files: 3,
              },
            ],
            move_problems: [],
            carry: [{ kind: "remember", file: "artist-genres.yaml", count: 2 }],
            pairs: [],
          },
        },
        {
          ...VARIANT,
          key: "v1",
          label: "Keep A and B, rename 1 album(s)",
          variant: {
            kind: "rename",
            field: "albumartist",
            scope: "album",
            old: "A + B",
            new: "A and B",
            matched_by: "fuzzy",
            ratio: 0.93,
            album_ids: ["album:8"],
            albums: [],
            moves: [],
            move_problems: ["A + B - X: outside the library folder (/elsewhere/X)"],
            carry: [],
            pairs: [],
          },
        },
      ],
    }),
  );
  renderApp("/review?profile=main");
  const card = await screen.findByTestId("choice-review");
  const [ok, blocked] = within(card).getAllByTestId("choice-option");
  expect(ok).toHaveTextContent("/m/A & B/Old → /m/A and B/Old (3 files)");
  expect(ok).toHaveTextContent("artist-genres.yaml: 2 remembered decisions");
  expect(ok).toHaveTextContent("Renames: A & B - Old");
  expect(within(ok as HTMLElement).getByRole("radio")).toBeEnabled();
  expect(blocked).toHaveTextContent("similar spelling (0.93)");
  expect(blocked).toHaveTextContent("outside the library folder");
  expect(within(blocked as HTMLElement).getByRole("radio")).toBeDisabled();
});

test("ARTIST_VARIANTS_13 Different artists remembers only the ticked pairs", async () => {
  const { calls } = setup(
    review({
      known_name: null,
      known_name_value: null,
      known_name_option: null,
      custom: [],
      suggested: null,
      options: [
        {
          ...VARIANT,
          key: "vd",
          label: "Different artists",
          variant: {
            kind: "different",
            field: "albumartist",
            scope: "album",
            old: "A and B",
            new: "A & B, Collaboration",
            matched_by: "key",
            pairs: [
              ["A and B", "A & B"],
              ["A and B", "Collaboration"],
            ],
          },
        },
      ],
    }),
  );
  renderApp("/review?profile=main");
  const card = await screen.findByTestId("choice-review");
  fireEvent.click(within(card).getByRole("radio", { name: "Different artists" }));
  const pairs = within(card).getByTestId("variant-pairs");
  fireEvent.click(within(pairs).getByLabelText("A and B / A & B"));
  fireEvent.click(within(pairs).getByLabelText("A and B / Collaboration"));
  expect(within(card).getByRole("button", { name: "Apply" })).toBeDisabled();
  fireEvent.click(within(pairs).getByLabelText("A and B / Collaboration"));
  fireEvent.click(within(card).getByRole("button", { name: "Apply" }));
  await waitFor(() => {
    expect(bodies(calls)).toHaveLength(1);
  });
  expect(bodies(calls)[0]).toMatchObject({
    option: "vd",
    different: [["A and B", "Collaboration"]],
  });
});

test("ARTIST_VARIANTS_12g ARTIST_VARIANTS_12h rename shows warning badge, queue alert, submit label and collapses moves", async () => {
  const moves = Array.from({ length: 7 }, (_, i) => ({
    album_id: `album:${String(i + 1)}`,
    label: `A & B - Album ${String(i + 1)}`,
    src_dir: `/m/A & B/Album ${String(i + 1)}`,
    dst_dir: `/m/A and B/Album ${String(i + 1)}`,
    files: 2,
  }));
  const { calls } = setup(
    review({
      known_name: null,
      known_name_value: null,
      known_name_option: null,
      custom: [],
      suggested: "v0",
      options: [
        {
          ...VARIANT,
          key: "v0",
          label: "Use A & B",
          variant: {
            kind: "use",
            field: "albumartist",
            scope: "album",
            old: "A and B",
            new: "A & B",
            matched_by: "key",
            album_ids: [],
            albums: [],
            moves: [],
            move_problems: [],
            carry: [],
            pairs: [],
          },
        },
        {
          ...VARIANT,
          key: "v1",
          label: "Keep A and B, rename 7 album(s)",
          variant: {
            kind: "rename",
            field: "albumartist",
            scope: "album",
            old: "A & B",
            new: "A and B",
            matched_by: "key",
            album_ids: moves.map((m) => m.album_id),
            albums: moves.map((m) => m.label),
            moves,
            move_problems: [],
            move_step_id: "final-move",
            carry: [],
            pairs: [],
          },
        },
      ],
    }),
  );
  renderApp("/review?profile=main");
  const card = await screen.findByTestId("choice-review");
  const [useOpt, renameOpt] = within(card).getAllByTestId("choice-option") as [
    HTMLElement,
    HTMLElement,
  ];
  expect(within(useOpt).queryByTestId("variant-rename-badge")).toBeNull();
  expect(within(renameOpt).getByTestId("variant-rename-badge")).toHaveTextContent(
    "renames library · 7 folder(s)",
  );
  // Preselected "Use" option has no rename warning and normal Apply button
  expect(within(card).queryByTestId("variant-rename-warning")).toBeNull();
  expect(within(card).getByRole("button", { name: "Apply" })).toBeEnabled();

  // Only first 5 moves shown initially; toggle expands to all 7 and collapses back
  expect(within(renameOpt).getAllByRole("listitem")).toHaveLength(5);
  const toggle = within(renameOpt).getByTestId("variant-moves-toggle");
  expect(toggle).toHaveTextContent("Show all 7 folder moves");
  fireEvent.click(toggle);
  expect(within(renameOpt).getAllByRole("listitem")).toHaveLength(7);
  expect(toggle).toHaveTextContent("Show fewer folder moves");
  fireEvent.click(toggle);
  expect(within(renameOpt).getAllByRole("listitem")).toHaveLength(5);

  // Selecting the rename option shows queue warning alert and explicit submit label
  fireEvent.click(within(renameOpt).getByRole("radio"));
  expect(within(card).getByTestId("variant-rename-warning")).toHaveTextContent(
    "Queues a rename of 7 existing library album(s) and 7 folder move(s) — runs when accepted at final-move.",
  );
  const submit = within(card).getByRole("button", {
    name: "Queue rename of 7 library album(s) at final-move",
  });
  fireEvent.click(submit);
  await waitFor(() => {
    expect(bodies(calls)).toHaveLength(1);
  });
  expect(bodies(calls)[0]).toMatchObject({ decision: "choose", option: "v1" });
});

test("CHOICE_SCOPE_1 and CHOICE_SCOPE_7 previews say what an option covers", async () => {
  const [collab, split] = review().options as [S["ChoiceOffer"], S["ChoiceOffer"]];
  const item = { scope: "item" as const, id: "item:1" };
  setup(
    review({
      options: [
        collab,
        {
          ...split,
          album_scope: false,
          preview: [{ target: item, field: "comments", before: null, after: "x", deleted: false }],
        },
        { ...split, key: "o2", label: "Keep", no_change: true, album_scope: false, preview: [] },
      ],
    }),
  );
  renderApp("/review?profile=main");
  const card = await screen.findByTestId("choice-review");
  const [album, tracks, keep] = within(card).getAllByTestId("choice-preview") as [
    HTMLElement,
    HTMLElement,
    HTMLElement,
  ];
  expect(album).toHaveTextContent("Applies to the whole album (12 tracks)");
  expect(tracks).not.toHaveTextContent("whole album");
  expect(keep).toHaveTextContent("Changes nothing");
  expect(keep).not.toHaveTextContent("whole album");
});

test("REVIEW_POLISH_7 shown rows the suggestion matched are highlighted in a compact table", async () => {
  setup(
    review({
      shown: { albumartist: "A & B", media: "Vinyl" },
      matched_shown: ["media"],
    }),
  );
  renderApp("/review?profile=main");
  const card = await screen.findByTestId("choice-review");
  const table = within(card).getByTestId("choice-shown");
  expect(table).toHaveStyle({ width: "auto" });
  const [artist, media] = within(table).getAllByRole("row");
  expect(artist).toHaveAttribute("data-with-row-border", "true");
  expect(media).toHaveAttribute("data-matched", "true");
  expect(within(media as HTMLElement).getByText("matched")).toBeInTheDocument();
  expect(artist).not.toHaveAttribute("data-matched");
  expect(within(artist as HTMLElement).queryByText("matched")).toBeNull();
});
