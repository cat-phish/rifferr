import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, expect, test } from "vitest";
import type { components } from "../api/schema";
import { type Call, FakeEventSource, mockApi, renderApp } from "../test-utils";
import { groupOptions } from "../lib/groupOptions";
import { disagreement, groupChoices, groupLinks } from "./ChoiceGroupView";

type S = components["schemas"];
const PROFILES = [{ name: "main", backend: "beets", vars: [], secrets: [], error: null }];
const RUN = "01BBBBBBBBBBBBBBBBBBBBBBBB";
const ALBUM = { scope: "album" as const, id: "album:1" };

function offer(key: string, label: string): S["ChoiceOffer"] {
  return {
    key,
    label,
    actions: [{ set: { genres: [label] } }],
    preview: [{ target: ALBUM, field: "genres", before: null, after: [label], deleted: false }],
    rule: true,
    from_ai: false,
    matched: 1,
    current: false,
    no_change: false,
    album_scope: true,
    remembered: 0,
  };
}

function review(
  id: string,
  artist: string | null,
  options: S["ChoiceOffer"][],
  over: Partial<S["ChoiceReview"]> = {},
): S["ChoiceReview"] {
  return {
    id,
    profile: "main",
    run_id: RUN,
    step_id: "genre-bucket",
    album_id: `album:${id}`,
    label: `${artist ?? ""} - ${id}`,
    album: `Album ${id}`,
    year: 1994,
    message: null,
    shown: { subgenres: ["Punk"] },
    options,
    suggested: options[0]?.key ?? null,
    custom: [{ field: "genres", kind: "list", value: [], suggestions: ["Punk", "Rock"] }],
    learn: null,
    on_reject: "stop",
    group_by: "albumartist",
    group_value: artist,
    matched_all: false,
    grouped: true,
    matched_more: 0,
    tracks: 10,
    state: "pending",
    created_at: `2026-11-28T12:00:0${id.slice(1)}Z`,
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

function item(r: S["ChoiceReview"]): S["QueueItem"] {
  return {
    busy: false,
    kind: "choice",
    id: r.id,
    profile: "main",
    run_id: RUN,
    workflow: "foobar-style",
    step_id: r.step_id,
    created_at: r.created_at,
    choice_review: r,
  };
}

const THREE = [
  review("c1", "Bad Religion", [offer("r0", "Punk"), offer("r1", "Rock")]),
  review("c2", "Bad Religion", [offer("r0", "Punk")]),
  review("c3", "Bad Religion", [offer("r1", "Rock")], { suggested: "r1" }),
  review("c4", "Slowdive", [offer("r2", "Shoegaze")]),
];

function setup(reviews: S["ChoiceReview"][]) {
  return mockApi({
    "GET /api/profiles": () => PROFILES,
    "GET /api/review": () => reviews.map(item),
    "GET /api/profiles/main/library/values": () => ({ rule_values: [], values: ["Epitaph"] }),
    "POST /api/choices/decisions": (call: Call) => {
      const body = call.body as { ids: string[] };
      return { results: body.ids.map((id) => ({ id, result: "queued", job_id: `j-${id}` })) };
    },
  });
}

const posted = (calls: Call[]) =>
  calls
    .filter((c) => c.method === "POST" && c.path === "/api/choices/decisions")
    .map((c) => c.body);

beforeEach(() => {
  window.localStorage.clear();
});

/** The switch remembered on for the genre step (CHOICE-GROUPS-2). */
const grouped = () => {
  window.localStorage.setItem("rifferr.review.group.genre-bucket", "1");
};

test("CHOICE_GROUPS_3 groups by value, oldest first; empty is its own group", () => {
  const groups = groupChoices(
    [...THREE, review("c5", null, []), review("c6", "bad religion", [])].map(item),
  );
  expect(groups.map((g) => [g.value, g.items.length])).toEqual([
    ["Bad Religion", 3],
    ["Slowdive", 1],
    [null, 1],
    ["bad religion", 1],
  ]);
});

test("CHOICE_GROUPS_15 an ungrouped review is always its own group", () => {
  const groups = groupChoices(
    [
      review("c1", "Collaboration", [], { grouped: false }),
      review("c2", "Collaboration", [], { grouped: false }),
      review("c3", null, [], { grouped: false }),
      review("c4", null, []),
    ].map(item),
  );
  expect(groups.map((g) => g.items.map((i) => i.id))).toEqual([["c1"], ["c2"], ["c3"], ["c4"]]);
});

test("CHOICE_GROUPS_5 options are the union, most albums first, suggestion by majority", () => {
  const { options, suggested } = groupOptions(THREE.slice(0, 3));
  expect(options.map((o) => [o.label, o.offered])).toEqual([
    ["Punk", 2],
    ["Rock", 2],
  ]);
  expect(suggested).toBe("Punk"); // c1 and c2 suggest Punk, c3 Rock
  expect(
    groupOptions([review("x", "A", [offer("r0", "Punk")], { suggested: null })]).suggested,
  ).toBe(null);
});

test("CHOICE_GROUPS_2 the switch shows only with two or more choices; off keeps cards", async () => {
  setup(THREE);
  renderApp("/review?profile=main");
  expect(await screen.findAllByTestId("choice-review")).toHaveLength(4);
  expect(screen.queryByTestId("choice-group")).toBeNull();
  fireEvent.click(screen.getByRole("switch", { name: "Group by albumartist" }));
  const group = await screen.findByTestId("choice-group");
  expect(within(group).getByTestId("choice-group-name")).toHaveTextContent("Bad Religion");
  expect(within(group).getAllByTestId("choice-group-album")).toHaveLength(3);
  expect(screen.getAllByTestId("choice-review")).toHaveLength(1); // Slowdive alone: own card
  expect(window.localStorage.getItem("rifferr.review.group.genre-bucket")).toBe("1");
});

test("CHOICE_GROUPS_4_6 unticked albums stay out; the decision names the label", async () => {
  const { calls } = setup(THREE);
  grouped();
  renderApp("/review?profile=main");
  const group = await screen.findByTestId("choice-group");
  fireEvent.click(within(group).getByRole("checkbox", { name: "Include Album c3" }));
  expect(within(group).getByTestId("choice-group-count")).toHaveTextContent("3 albums, 2 ticked");
  const [punk] = within(group).getAllByTestId("choice-group-option");
  expect(punk).toHaveTextContent("Punksuggestedchanges 2 of 2");
  fireEvent.click(within(group).getByRole("button", { name: "Apply to 2 albums" }));
  await waitFor(() => {
    expect(posted(calls)).toHaveLength(1);
  });
  expect(posted(calls)).toEqual([
    {
      ids: ["c1", "c2"],
      decision: "choose",
      option: "Punk",
      values: null,
      ai_label: null,
      note: null,
    },
  ]);
});

test("FIELD_SUGGEST_5 CHOICE_GROUPS_6 custom values go to every ticked album", async () => {
  const text = { custom: [{ field: "label", kind: "text" as const, value: null }] };
  const { calls } = setup(THREE.slice(0, 2).map((r) => ({ ...r, ...text })));
  grouped();
  renderApp("/review?profile=main");
  const group = await screen.findByTestId("choice-group");
  fireEvent.click(within(within(group).getByTestId("choice-group-custom")).getByRole("radio"));
  const input = within(group).getByLabelText("label", { selector: "input" });
  fireEvent.focus(input);
  fireEvent.change(input, { target: { value: "Epi" } });
  fireEvent.click(await screen.findByRole("option", { name: "Epitaph" }));
  expect(posted(calls)).toEqual([]);
  fireEvent.click(within(group).getByRole("button", { name: "Apply to 2 albums" }));
  await waitFor(() => {
    expect(posted(calls)).toHaveLength(1);
  });
  expect(posted(calls)[0]).toMatchObject({
    ids: ["c1", "c2"],
    option: "custom",
    values: { label: "Epitaph" },
  });
});

test("CHOICE_GROUPS_4 each row shows the original year, else year, else none", async () => {
  setup([
    review("c1", "Bad Religion", [offer("r0", "Punk")], { original_year: 1979, year: 2020 }),
    review("c2", "Bad Religion", [offer("r0", "Punk")]),
    review("c3", "Bad Religion", [offer("r0", "Punk")], { year: null }),
  ]);
  grouped();
  renderApp("/review?profile=main");
  const group = await screen.findByTestId("choice-group");
  const names = within(group)
    .getAllByTestId("choice-group-album-name")
    .map((e) => e.textContent);
  expect(names).toEqual(["Album c1 (1979)", "Album c2 (1994)", "Album c3"]);
});

test("CHOICE_GROUPS_5 group custom starts empty even when albums have text values", async () => {
  const text = { custom: [{ field: "label", kind: "text" as const, value: "Epitaph" }] };
  setup(THREE.slice(0, 2).map((r) => ({ ...r, ...text })));
  grouped();
  renderApp("/review?profile=main");
  const group = await screen.findByTestId("choice-group");
  fireEvent.click(within(within(group).getByTestId("choice-group-custom")).getByRole("radio"));
  expect(within(group).getByLabelText("label", { selector: "input" })).toHaveValue("");
});

test("CHOICE_GROUPS_6 group custom sends only the edited fields", async () => {
  const both = {
    custom: [
      { field: "genres", kind: "list" as const, value: ["Punk"] },
      { field: "label", kind: "text" as const, value: "Epitaph" },
    ],
  };
  const { calls } = setup(THREE.slice(0, 2).map((r) => ({ ...r, ...both })));
  grouped();
  renderApp("/review?profile=main");
  const group = await screen.findByTestId("choice-group");
  fireEvent.click(within(within(group).getByTestId("choice-group-custom")).getByRole("radio"));
  fireEvent.change(within(group).getByLabelText("label", { selector: "input" }), {
    target: { value: "Fat" },
  });
  fireEvent.click(within(group).getByRole("button", { name: "Apply to 2 albums" }));
  await waitFor(() => {
    expect(posted(calls)).toHaveLength(1);
  });
  expect(posted(calls)[0]).toMatchObject({ values: { label: "Fat" } });
  expect((posted(calls)[0] as { values: object }).values).not.toHaveProperty("genres");
});

test("CHOICE_GROUPS_6 failed albums are reported and stay", async () => {
  mockApi({
    "GET /api/profiles": () => PROFILES,
    "GET /api/review": () => THREE.slice(0, 2).map(item),
    "POST /api/choices/decisions": () => ({
      results: [
        { id: "c1", result: "queued", job_id: "j1" },
        { id: "c2", result: "failed", reason: "the album is gone" },
      ],
    }),
  });
  grouped();
  renderApp("/review?profile=main");
  const group = await screen.findByTestId("choice-group");
  fireEvent.click(within(group).getByRole("button", { name: "Skip 2" }));
  expect(await screen.findByTestId("group-failures")).toHaveTextContent(
    "1 album could not be decided: Bad Religion - c2 (the album is gone)",
  );
});

test("CHOICE_GROUPS_10 AI suggestions show per album, never preselected", async () => {
  const ai: S["ChoiceAI"] = {
    suggestions: [
      {
        rank: 1,
        label: "Skate Punk",
        option: null,
        rule: null,
        values: {},
        new: true,
        confidence: 0.6,
        rationale: "",
      },
    ],
    provider: "fake",
    model: "m",
    prompt_version: 1,
    usage: {},
    cached: false,
    auto: true,
    group: false,
    at: null,
    error: null,
  };
  setup([
    THREE[0] as S["ChoiceReview"],
    { ...(THREE[1] as S["ChoiceReview"]), ai, suggested: null },
  ]);
  grouped();
  renderApp("/review?profile=main");
  const group = await screen.findByTestId("choice-group");
  expect(within(group).getByTestId("choice-group-ai")).toHaveTextContent("AI suggests: Skate Punk");
  const [punk] = within(group).getAllByTestId("choice-group-option");
  expect(within(punk as HTMLElement).getByRole("radio")).toBeChecked(); // the rules' Punk
});

function aiSays(...labels: string[]): S["ChoiceAI"] {
  return {
    suggestions: labels.map((label, i) => ({
      rank: i + 1,
      label,
      option: null,
      rule: null,
      values: { genres: [label] },
      new: true,
      confidence: 0.6,
      rationale: "",
    })),
    provider: "fake",
    model: "m",
    prompt_version: 1,
    usage: {},
    cached: false,
    auto: false,
    group: false,
    at: null,
    error: null,
  };
}

test("CHOICE_MEMORY_6a group options keep current and remembered marks", () => {
  const rock = { ...offer("r1", "Rock"), current: true, remembered: 3 };
  const { options } = groupOptions([
    review("c1", "A", [rock]),
    review("c2", "A", [offer("r1", "Rock")]),
  ]);
  expect(options.map((o) => [o.label, o.offered, o.current, o.remembered])).toEqual([
    ["Rock", 2, 1, 3],
  ]);
});

test("CHOICE_MEMORY_6b disagreeing suggestions are counted, AI first when no rule", () => {
  const reviews = [
    review("c1", "A", [offer("r0", "Hip Hop")]),
    review("c2", "A", [offer("r0", "Hip Hop")]),
    review("c3", "A", [], { suggested: null, ai: aiSays("Country") }),
  ];
  expect(disagreement(reviews)).toEqual([
    ["Hip Hop", 2],
    ["Country", 1],
  ]);
  expect(disagreement(reviews.slice(0, 2))).toEqual([]);
});

test("CHOICE_MEMORY_6b_7 the card warns and offers AI suggestions as options", async () => {
  const { calls } = setup([
    review("c1", "Bad Religion", [offer("r0", "Punk")]),
    review("c2", "Bad Religion", [offer("r0", "Punk")], { ai: aiSays("Skate Punk") }),
    review("c3", "Bad Religion", [offer("r1", "Rock")], { ai: aiSays("Skate Punk") }),
  ]);
  grouped();
  renderApp("/review?profile=main");
  const group = await screen.findByTestId("choice-group");
  expect(within(group).getByTestId("choice-group-conflict")).toHaveTextContent(
    "The albums disagree: 2 suggest Punk, 1 suggests Rock",
  );
  const ai = within(group).getByTestId("choice-group-ai-option");
  expect(ai).toHaveTextContent("Skate Punk2 of 3");
  expect(within(ai).getByRole("radio")).not.toBeChecked(); // never preselected
  fireEvent.click(within(ai).getByRole("radio"));
  fireEvent.click(within(group).getByRole("button", { name: "Apply to 3 albums" }));
  await waitFor(() => {
    expect(posted(calls)).toHaveLength(1);
  });
  expect(posted(calls)[0]).toMatchObject({
    option: "custom",
    values: { genres: ["Skate Punk"] },
    ai_label: "Skate Punk",
  });
});

test("CHOICE_MEMORY_8 Ask AI for the group sends the ticked albums", async () => {
  const input = { ai_input: { album: "x", custom: ["genres"] } as S["ChoiceSuggestInput"] };
  const reviews = THREE.slice(0, 3).map((r) => ({ ...r, ...input }));
  const { calls } = mockApi({
    "GET /api/profiles": () => PROFILES,
    "GET /api/review": () => reviews.map(item),
    "POST /api/choices/ai-suggest-group": () => ({ job: "j", total: 1 }),
  });
  grouped();
  renderApp("/review?profile=main");
  const group = await screen.findByTestId("choice-group");
  fireEvent.click(within(group).getByRole("checkbox", { name: "Include Album c3" }));
  fireEvent.click(within(group).getByTestId("choice-group-ask-ai"));
  await waitFor(() => {
    expect(calls.some((c) => c.path === "/api/choices/ai-suggest-group")).toBe(true);
  });
  const sent = calls.find((c) => c.path === "/api/choices/ai-suggest-group");
  expect(sent?.body).toEqual({ ids: ["c1", "c2"], refresh: false });
});

test("CHOICE_MEMORY_9 group_default starts grouped; a saved choice wins", async () => {
  const on = THREE.map((r) => ({ ...r, group_default: true }));
  setup(on);
  const view = renderApp("/review?profile=main");
  expect(await screen.findByTestId("choice-group")).toBeInTheDocument();
  view.unmount();
  window.localStorage.setItem("rifferr.review.group.genre-bucket", "0");
  setup(on);
  renderApp("/review?profile=main");
  expect(await screen.findAllByTestId("choice-review")).toHaveLength(4);
  expect(screen.queryByTestId("choice-group")).toBeNull();
});

test("CHOICE_GROUPS_12 a card lists its matching tracks", async () => {
  setup([
    review("c1", "Bad Religion", [offer("o0", "Christmas")], {
      matched_tracks: [
        { item_id: "i2", label: "2. Sleigh Ride", title: "Sleigh Ride", facts: ["christmas_hits"] },
      ],
      matched_facts: ["christmas_hits"],
      matched_more: 2,
    }),
  ]);
  renderApp("/review?profile=main");
  const tracks = await screen.findByTestId("matching-tracks");
  expect(within(tracks).getByTestId("matching-track")).toHaveTextContent(
    "2. Sleigh Ride (christmas_hits)",
  );
  expect(within(tracks).getByTestId("matching-more")).toHaveTextContent("and 2 more");
});

test("CHOICE_GROUPS_12 every track matching reads all N tracks", async () => {
  setup([
    review("c1", "Bad Religion", [offer("o0", "Christmas")], {
      matched_tracks: [
        { item_id: "i1", label: "1. A", title: "A", facts: ["christmas_hits"] },
        { item_id: "i2", label: "2. B", title: "B", facts: ["christmas_hits"] },
      ],
      matched_facts: ["christmas_hits"],
      matched_all: true,
    }),
  ]);
  renderApp("/review?profile=main");
  expect(await screen.findByTestId("matching-all")).toHaveTextContent(
    "all 2 tracks (christmas_hits)",
  );
});

test("CHOICE_SCOPE_5 the list says how many of the album's tracks match", async () => {
  setup([
    review("c1", "Punk Junkies", [offer("o0", "Christmas")], {
      matched_tracks: [
        {
          item_id: "i7",
          label: "7. Christmas in Prison",
          title: "Christmas in Prison",
          facts: ["christmas_hits"],
          spans: [[0, 9]],
        },
      ],
      matched_facts: ["christmas_hits"],
      tracks: 12,
    }),
  ]);
  renderApp("/review?profile=main");
  expect(await screen.findByTestId("matching-count")).toHaveTextContent("1 of 12 tracks match");
});

test("CHOICE_SCOPE_6 matched parts of a title are marked, as text only", async () => {
  setup([
    review("c1", "Punk Junkies", [offer("o0", "Christmas")], {
      matched_tracks: [
        {
          item_id: "i7",
          label: "7. <b>Xmas</b> in Prison",
          title: "<b>Xmas</b> in Prison",
          facts: [],
          spans: [[3, 7]],
        },
        { item_id: "i8", label: "8. Plain", title: "Plain", facts: [] },
      ],
      tracks: 12,
    }),
  ]);
  renderApp("/review?profile=main");
  const [marked, plain] = (await screen.findAllByTestId("matching-track")) as [
    HTMLElement,
    HTMLElement,
  ];
  expect(marked).toHaveTextContent("7. <b>Xmas</b> in Prison");
  expect(marked.querySelector("b")).toBeNull();
  expect([...marked.querySelectorAll("mark")].map((m) => m.textContent)).toEqual(["Xmas"]);
  expect(plain.querySelector("mark")).toBeNull();
});

test("CHOICE_GROUPS_9 a review that arrives later joins unticked, marked new", async () => {
  let reviews = THREE.slice(0, 2);
  const { calls } = mockApi({
    "GET /api/profiles": () => PROFILES,
    "GET /api/review": () => reviews.map(item),
    "POST /api/choices/decisions": () => ({ results: [] }),
  });
  grouped();
  renderApp("/review?profile=main");
  const group = await screen.findByTestId("choice-group");
  expect(within(group).getAllByTestId("choice-group-album")).toHaveLength(2);
  reviews = THREE.slice(0, 3);
  act(() => {
    FakeEventSource.last("/api/events").emit(
      "choice.requested",
      {
        seq: 9,
        ts: "2026-11-28T12:00:09Z",
        run_id: RUN,
        type: "choice.requested",
        step_id: "genre-bucket",
        data: { review_id: "c3", group_value: "Bad Religion" },
      },
      9,
    );
  });
  await waitFor(() => {
    expect(within(group).getAllByTestId("choice-group-album")).toHaveLength(3);
  });
  const late = within(group)
    .getAllByTestId("choice-group-album")
    .find((row) => row.getAttribute("data-id") === "c3");
  expect(late).toBeDefined();
  expect(within(late as HTMLElement).getByTestId("choice-group-new")).toBeVisible();
  expect(within(late as HTMLElement).getByRole("checkbox")).not.toBeChecked();
  fireEvent.click(within(group).getByRole("button", { name: "Skip 2" }));
  await waitFor(() => {
    expect(posted(calls)).toHaveLength(1);
  });
  expect(posted(calls)[0]).toMatchObject({ ids: ["c1", "c2"], decision: "skip" });
});

test("SEARCH_LINKS_7 REVIEW_POLISH_4 a group card links only when lists and artist agree", () => {
  const artist = {
    name: "artist",
    links: [{ name: "Discogs", url: "https://d.example/?q={artist}" }],
  };
  const release = {
    name: "release",
    links: [{ name: "Discogs", url: "https://d.example/?q={query}" }],
  };
  const on = {
    link_lists: ["artist", "release"],
    artist: "Bad Religion",
    search_link_groups: [artist, release],
  };
  const a = review("c1", "Bad Religion", [offer("o0", "Punk")], on);
  const b = review("c2", "Bad Religion", [offer("o0", "Punk")], on);
  // release searches one album ({query}), so only artist shows on the group card.
  expect(groupLinks([a, b])).toEqual({
    groups: [artist],
    query: { artist: "Bad Religion", album: "" },
  });
  expect(groupLinks([a, { ...b, artist: "Other" }])).toBeNull();
  expect(groupLinks([a, { ...b, link_lists: ["artist"] }])).toBeNull();
  expect(groupLinks([{ ...a, link_lists: [] }])).toBeNull();
  expect(groupLinks([{ ...a, search_link_groups: [release] }])).toBeNull();
});

test("REVIEW_POLISH_1 a step without group_by shows no group switch", async () => {
  setup(THREE.map((r) => ({ ...r, group_by: null, group_value: null })));
  renderApp("/review?profile=main");
  expect(await screen.findAllByTestId("choice-review")).toHaveLength(4);
  expect(screen.queryByRole("switch", { name: /Group by/ })).toBeNull();
});

test("CHOICE_GROUPS_14 an album suggesting something else than the group is flagged", async () => {
  setup(THREE);
  grouped();
  renderApp("/review?profile=main");
  const group = await screen.findByTestId("choice-group");
  // c1 and c2 suggest Punk (preselected); c3 suggests Rock.
  const flags = within(group).getAllByTestId("choice-group-own-suggestion");
  expect(flags.map((f) => f.textContent)).toEqual(["suggests Rock"]);
  const row = flags[0]?.closest("[data-testid=choice-group-album]");
  expect(row?.getAttribute("data-id")).toBe("c3");
  expect(within(group).getByTestId("choice-group-differ")).toHaveTextContent(
    "1 album suggests something else",
  );
});

test("ARTIST_VARIANTS_12g ARTIST_VARIANTS_12h grouped variant card shows rename badge, details, warning alert and disables blocked rename", async () => {
  window.localStorage.setItem("rifferr.review.group.artist-variants", "1");
  const moves = Array.from({ length: 6 }, (_, i) => ({
    album_id: `album:${String(i + 10)}`,
    label: `A & B - Old ${String(i + 1)}`,
    src_dir: `/m/A & B/Old ${String(i + 1)}`,
    dst_dir: `/m/A and B/Old ${String(i + 1)}`,
    files: 3,
  }));
  const opts: S["ChoiceOffer"][] = [
    {
      ...offer("v0", "Use A & B"),
      actions: [{ set: { albumartist: "A & B" } }],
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
      ...offer("v1", "Keep A and B, rename 6 album(s)"),
      actions: [],
      preview: [],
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
        carry: [{ kind: "remember", file: "artist-genres.yaml", count: 2 }],
        pairs: [],
      },
    },
    {
      ...offer("v2", "Keep A and B, rename 1 album(s)"),
      actions: [],
      preview: [],
      variant: {
        kind: "rename",
        field: "albumartist",
        scope: "album",
        old: "A + B",
        new: "A and B",
        matched_by: "key",
        album_ids: ["album:99"],
        albums: ["A + B - Blocked"],
        moves: [],
        move_problems: ["A + B - Blocked: outside the library folder (/elsewhere/Blocked)"],
        move_step_id: "final-move",
        carry: [],
        pairs: [],
      },
    },
  ];
  const reviews = [
    review("c1", "A and B", opts, { step_id: "artist-variants", suggested: null }),
    review("c2", "A and B", opts, { step_id: "artist-variants", suggested: null }),
  ];
  const { calls } = setup(reviews);
  renderApp("/review?profile=main");
  const group = await screen.findByTestId("choice-group");
  const [useOpt, okRename, blockedRename] = within(group).getAllByTestId("choice-group-option") as [
    HTMLElement,
    HTMLElement,
    HTMLElement,
  ];
  expect(within(useOpt).queryByTestId("variant-rename-badge")).toBeNull();
  expect(within(okRename).getByTestId("variant-rename-badge")).toHaveTextContent(
    "renames library · 6 folder(s)",
  );
  // Collapsible moves (>5) and carry shown in grouped card
  expect(within(okRename).getAllByRole("listitem")).toHaveLength(5);
  fireEvent.click(within(okRename).getByTestId("variant-moves-toggle"));
  expect(within(okRename).getAllByRole("listitem")).toHaveLength(6);
  expect(within(okRename).getByTestId("variant-carry")).toHaveTextContent(
    "artist-genres.yaml: 2 remembered decisions",
  );
  // Blocked rename option is disabled and shows problem
  expect(within(blockedRename).getByRole("radio")).toBeDisabled();
  expect(within(blockedRename).getByTestId("variant-problems")).toHaveTextContent(
    "outside the library folder",
  );

  // Selecting the rename option shows queue warning alert and yellow queue submit label
  fireEvent.click(within(okRename).getByRole("radio"));
  expect(within(group).getByTestId("variant-rename-warning")).toHaveTextContent(
    "Queues a rename of 6 existing library album(s) and 6 folder move(s) — runs when accepted at final-move (queued once for the group).",
  );
  fireEvent.click(
    within(group).getByRole("button", {
      name: "Queue rename of 6 library album(s) at final-move (2 albums)",
    }),
  );
  await waitFor(() => {
    expect(posted(calls)).toHaveLength(1);
  });
  expect(posted(calls)[0]).toMatchObject({
    ids: ["c1", "c2"],
    decision: "choose",
    option: "Keep A and B, rename 6 album(s)",
  });
});

const keep = (key: string): S["ChoiceOffer"] => ({
  ...offer(key, "Not a holiday album"),
  actions: [],
  preview: [],
  rule: false,
  no_change: true,
  album_scope: false,
});

test("CHOICE_SCOPE_4 a no-change option sorts first and wins the preselection", () => {
  const xmas = (id: string, suggested: string) =>
    review(id, "A", [offer("o0", "Christmas"), keep("o1")], { suggested });
  const { options, suggested } = groupOptions([
    xmas("a1", "o0"),
    xmas("a2", "o1"),
    xmas("a3", "o1"),
  ]);
  expect(options.map((o) => [o.label, o.offered, o.noChange])).toEqual([
    ["Christmas", 3, false],
    ["Not a holiday album", 3, true],
  ]);
  expect(suggested).toBe("Not a holiday album");
});

test("CHOICE_SCOPE_4 on a tie the earlier option wins", () => {
  const xmas = (id: string, suggested: string) =>
    review(id, "A", [offer("o0", "Christmas"), keep("o1")], { suggested });
  expect(groupOptions([xmas("a1", "o1"), xmas("a2", "o0")]).suggested).toBe("Christmas");
});

test("CHOICE_SCOPE_1 and CHOICE_SCOPE_7 the group card says what each option covers", async () => {
  const xmas = (id: string) =>
    review(id, "A", [offer("o0", "Christmas"), keep("o1")], { suggested: "o1" });
  grouped();
  setup([xmas("c1"), xmas("c2")]);
  renderApp("/review?profile=main");
  const [christmas, none] = (await screen.findAllByTestId("choice-group-option")) as [
    HTMLElement,
    HTMLElement,
  ];
  expect(christmas).toHaveTextContent("Applies to the whole album");
  expect(none).toHaveTextContent("Changes nothing");
  expect(none).not.toHaveTextContent("changes 2 of 2");
});

test("REVIEW_POLISH_6 a group card marks each album's matched shown fields", async () => {
  setup([
    review("c1", "Bad Religion", [offer("r0", "Punk")], { matched_shown: ["subgenres"] }),
    review("c2", "Bad Religion", [offer("r0", "Punk")]),
  ]);
  grouped();
  renderApp("/review?profile=main");
  const group = await screen.findByTestId("choice-group");
  const marked = within(group)
    .getAllByText("subgenres")
    .map((el) => el.parentElement?.getAttribute("data-matched") ?? null);
  expect(marked).toEqual(["true", null]);
});
