import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { expect, test } from "vitest";
import { type Call, err, mockApi, renderApp } from "../test-utils";

const PROFILES = [{ name: "main", backend: "beets", vars: [], secrets: [], error: null }];
const RULES = {
  "GET /api/profiles/main/rules": () => ({
    files: [
      {
        kind: "remember",
        file: "artist-genres.yaml",
        used_by: ["main / genre-bucket"],
        exists: true,
      },
      { kind: "rules", file: "genres.yaml", used_by: ["main / genre-bucket"], exists: true },
    ],
    artist_names_used_by: ["main / artist-names"],
  }),
  "GET /api/profiles/main/artist-names": () => ({ file: "/b/a.yaml", names: [], message: null }),
  "GET /api/profiles/main/artist-variants/memory": () => ({
    file: "/b/variants-memory.yaml",
    different: [["Hank Williams", "Hank Williams Jr."]],
    preferred: { "merle haggard & the strangers": "Merle Haggard & The Strangers" },
    message: null,
  }),
};

function setup(over: Record<string, (c: Call) => unknown> = {}) {
  return mockApi({ "GET /api/profiles": () => PROFILES, ...RULES, ...over });
}

const sent = (calls: Call[], method: string, path: string) =>
  calls.filter((c) => c.method === method && c.path === path).map((c) => c.body);

test("CHOICE_MEMORY_8b Rules is in the nav; files say which steps use them", async () => {
  setup();
  renderApp("/?profile=main");
  fireEvent.click(await screen.findByRole("link", { name: "Rules" }));
  const remember = await screen.findByTestId("rules-remember");
  expect(within(remember).getByTestId("rules-used-by")).toHaveTextContent(
    "Used by main / genre-bucket",
  );
  expect(screen.getByTestId("rules-file")).toHaveTextContent("genres.yaml");
  expect(
    within(screen.getByTestId("rules-artist-names")).getByTestId("rules-used-by"),
  ).toHaveTextContent("Used by main / artist-names");
});

test("CHOICE_MEMORY_8c the remember editor changes a label, removes an entry, saves", async () => {
  const { calls } = setup({
    "GET /api/profiles/main/rules/remember": () => ({
      file: "artist-genres.yaml",
      sha256: "h1",
      remembered: { "Post Malone": { Country: 1, "Hip Hop": 5 } },
    }),
    "PUT /api/profiles/main/rules/remember": () => ({
      file: "artist-genres.yaml",
      sha256: "h2",
      remembered: { "Post Malone": { "Hip-Hop": 5 } },
    }),
  });
  renderApp("/rules?profile=main");
  expect(await screen.findAllByTestId("remember-row")).toHaveLength(2);
  fireEvent.change(screen.getByDisplayValue("Hip Hop"), { target: { value: "Hip-Hop" } });
  fireEvent.click(screen.getByRole("button", { name: "Remove Country for Post Malone" }));
  fireEvent.click(screen.getByRole("button", { name: "Save" }));
  await waitFor(() => {
    expect(sent(calls, "PUT", "/api/profiles/main/rules/remember")).toHaveLength(1);
  });
  expect(sent(calls, "PUT", "/api/profiles/main/rules/remember")[0]).toEqual({
    sha256: "h1",
    remembered: { "Post Malone": { "Hip-Hop": 5 } },
  });
  await waitFor(() => {
    expect(screen.queryByRole("button", { name: "Save" })).toBeNull();
  });
});

test("CHOICE_MEMORY_8c a file changed meanwhile is refused with a reload", async () => {
  setup({
    "GET /api/profiles/main/rules/remember": () => ({
      file: "artist-genres.yaml",
      sha256: "h1",
      remembered: { A: { Rock: 1 } },
    }),
    "PUT /api/profiles/main/rules/remember": () => err(409, "changed", "changed; reload it"),
  });
  renderApp("/rules?profile=main");
  fireEvent.click(await screen.findByRole("button", { name: "Remove Rock for A" }));
  fireEvent.click(screen.getByRole("button", { name: "Save" }));
  expect(await screen.findByTestId("remember-error")).toHaveTextContent("changed; reload it");
});

// -- C-ALBUM-FACTS ALBUM-FACTS-7a --------------------------------------------------------

test("CHOICE_MEMORY_8d known artist names: list, filter, add and remove", async () => {
  let names = ["AC/DC", "Simon & Garfunkel"];
  const out = (message: string | null = null) => ({ file: "/b/artist-names.yaml", names, message });
  const { calls } = setup({
    ...RULES,
    "GET /api/profiles/main/artist-names": () => out(),
    "POST /api/profiles/main/artist-names": (c) => {
      names = [...names, (c.body as { name: string }).name];
      return out("added");
    },
    "DELETE /api/profiles/main/artist-names": (c) => {
      names = names.filter((n) => n !== (c.body as { name: string }).name);
      return out("removed");
    },
  });
  renderApp("/rules?profile=main");
  const list = await screen.findByTestId("artist-names-list");
  expect(within(list).getAllByRole("row")).toHaveLength(2);
  fireEvent.change(screen.getByLabelText("Add a name"), {
    target: { value: "Merle Haggard And The Strangers" },
  });
  fireEvent.click(screen.getByRole("button", { name: "Add" }));
  await waitFor(() => {
    expect(within(screen.getByTestId("artist-names-list")).getAllByRole("row")).toHaveLength(3);
  });
  fireEvent.click(screen.getByRole("button", { name: "Remove AC/DC" }));
  await waitFor(() => {
    expect(screen.queryByRole("button", { name: "Remove AC/DC" })).toBeNull();
  });
  expect(sent(calls, "DELETE", "/api/profiles/main/artist-names")).toEqual([{ name: "AC/DC" }]);
});

test("ARTIST_VARIANTS_15 lists remembered variants and forgets one", async () => {
  const { calls } = setup({
    "DELETE /api/profiles/main/artist-variants/memory": () => ({
      file: "/b/variants-memory.yaml",
      different: [],
      preferred: { "merle haggard & the strangers": "Merle Haggard & The Strangers" },
      message: "forgot",
    }),
  });
  renderApp("/rules?profile=main");
  const section = await screen.findByTestId("rules-artist-variants");
  const list = await within(section).findByTestId("artist-variants-list");
  expect(list).toHaveTextContent(/Hank Williams \/ Hank Williams Jr\.\s*different artists/);
  expect(list).toHaveTextContent(/Merle Haggard & The Strangers\s*chosen spelling/);
  fireEvent.click(within(list).getByLabelText("Forget Hank Williams / Hank Williams Jr."));
  await waitFor(() => {
    expect(sent(calls, "DELETE", "/api/profiles/main/artist-variants/memory")).toEqual([
      { different: ["Hank Williams", "Hank Williams Jr."] },
    ]);
  });
  await waitFor(() => {
    expect(within(section).getByTestId("artist-variants-list")).not.toHaveTextContent("Hank");
  });
});
