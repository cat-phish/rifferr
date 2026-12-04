import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { expect, test } from "vitest";
import type { components } from "../api/schema";
import { type Call, err, mockApi, renderApp } from "../test-utils";

type S = components["schemas"];
const PROFILES = [{ name: "main", backend: "beets", vars: [], secrets: [], error: null }];
const SECRET = "sk-test-0123456789";

function view(over: Partial<S["SettingsView"]> = {}, keyring = true): S["SettingsView"] {
  return {
    section: "ai",
    title: "AI",
    base_hash: "a".repeat(64),
    schema: {},
    values: {
      concurrency: 2,
      timeout: "60s",
      cache_ttl: "90d",
      lookalikes: null,
      providers: [
        { name: "claude", type: "anthropic", model: "m1", api_key: null, enabled: true },
        {
          name: "nas",
          type: "openai-compatible",
          model: "qwen3",
          base_url: "http://127.0.0.1:11434/v1",
          enabled: true,
        },
      ],
      suggest: { mode: "unsure", steps: {} },
    },
    ai: {
      provider_types: ["anthropic", "openai-compatible"],
      keyring,
      providers: [
        {
          name: "claude",
          key_set: false,
          key_secret: null,
          host: "api.anthropic.com",
          local: false,
        },
        { name: "nas", key_set: false, key_secret: null, host: "127.0.0.1", local: true },
      ],
      steps: [
        {
          ref: "foobar-style/genre-bucket",
          workflow: "foobar-style",
          step_id: "genre-bucket",
          mode: null,
        },
      ],
    },
    ...over,
  };
}

function setup(routes: Record<string, (call: Call) => unknown> = {}, keyring = true) {
  return mockApi({
    "GET /api/profiles": () => PROFILES,
    "GET /api/profiles/main/settings": () => [{ id: "ai", title: "AI" }],
    "GET /api/profiles/main/settings/ai": () => view({}, keyring),
    ...(routes as Record<string, (call: Call) => never>),
  });
}

const sent = (calls: Call[], method: string, path: string) =>
  calls.filter((c) => c.method === method && c.path === path).map((c) => c.body);

test("SETTINGS_1 Settings in the nav opens the AI section", async () => {
  setup();
  renderApp("/settings?profile=main");
  expect(await screen.findByRole("tab", { name: "AI" })).toBeInTheDocument();
  expect(await screen.findByTestId("settings-ai")).toBeInTheDocument();
  expect(screen.getByRole("link", { name: /Settings/ })).toBeInTheDocument();
});

test("SETTINGS_5 edit, discard and save the AI section with the loaded hash", async () => {
  const { calls } = setup({
    "PUT /api/profiles/main/settings/ai": (c) => ({
      ...view(),
      values: (c.body as { values: Record<string, never> }).values,
      base_hash: "b".repeat(64),
    }),
  });
  renderApp("/settings?profile=main");
  const page = await screen.findByTestId("settings-ai");
  const save = within(page).getByRole("button", { name: "Save" });
  expect(save).toBeDisabled();
  const [model] = within(page).getAllByLabelText("Model");
  fireEvent.change(model as HTMLElement, { target: { value: "m2" } });
  expect(save).toBeEnabled();
  fireEvent.click(within(page).getByRole("button", { name: "Discard" }));
  expect(save).toBeDisabled();
  fireEvent.click(within(page).getByRole("button", { name: "Move nas up" }));
  fireEvent.click(save);
  await waitFor(() => {
    expect(sent(calls, "PUT", "/api/profiles/main/settings/ai")).toHaveLength(1);
  });
  const body = sent(calls, "PUT", "/api/profiles/main/settings/ai")[0] as {
    values: { providers: { name: string }[] };
    base_hash: string;
  };
  expect(body.base_hash).toBe("a".repeat(64));
  expect(body.values.providers.map((p) => p.name)).toEqual(["nas", "claude"]);
  expect(within(page).getAllByTestId("remote-notice")).toHaveLength(1);
  expect(within(page).getByTestId("suggest-override")).toHaveTextContent(
    "foobar-style/genre-bucket",
  );
});

test("SETTINGS_3 a conflict offers reload or overwrite with the newer hash", async () => {
  let puts = 0;
  const { calls } = setup({
    "PUT /api/profiles/main/settings/ai": () => {
      puts += 1;
      return puts === 1 ? err(409, "conflict", "profile.yaml changed") : view();
    },
  });
  renderApp("/settings?profile=main");
  const page = await screen.findByTestId("settings-ai");
  fireEvent.change(within(page).getByLabelText("Timeout"), { target: { value: "30s" } });
  fireEvent.click(within(page).getByRole("button", { name: "Save" }));
  const notice = await screen.findByTestId("settings-conflict");
  fireEvent.click(within(notice).getByRole("button", { name: "Overwrite with my edits" }));
  await waitFor(() => {
    expect(sent(calls, "PUT", "/api/profiles/main/settings/ai")).toHaveLength(2);
  });
});

test("SETTINGS_2 field errors show at the field", async () => {
  setup({
    "PUT /api/profiles/main/settings/ai": () => ({
      status: 400,
      body: {
        error: {
          code: "invalid_settings",
          message: "invalid: timeout",
          details: [{ field: "timeout", message: "not a duration" }],
        },
      },
    }),
  });
  renderApp("/settings?profile=main");
  const page = await screen.findByTestId("settings-ai");
  fireEvent.change(within(page).getByLabelText("Timeout"), { target: { value: "soon" } });
  fireEvent.click(within(page).getByRole("button", { name: "Save" }));
  expect(await within(page).findByText("not a duration")).toBeInTheDocument();
});

test("SETTINGS_6 the key is write-only and SETTINGS_7 test connection shows the model", async () => {
  const { calls } = setup({
    "PUT /api/profiles/main/settings/ai/providers/claude/key": () => ({
      provider: "claude",
      key_set: true,
      keyring: true,
      secret: "ai-claude",
      env_var: "RIFFERR_MAIN_CLAUDE_KEY",
      env_line: "secrets: {ai-claude: env:RIFFERR_MAIN_CLAUDE_KEY}",
    }),
    "POST /api/profiles/main/settings/ai/providers/claude/test": () => ({
      ok: true,
      provider: "claude",
      model: "m1-2026",
      error: null,
    }),
  });
  renderApp("/settings?profile=main");
  const page = await screen.findByTestId("settings-ai");
  const [claude] = within(page).getAllByTestId("provider-key");
  const card = claude as HTMLElement;
  const input = within(card).getByLabelText(/API key/);
  expect(input).toHaveAttribute("type", "password");
  fireEvent.change(input, { target: { value: SECRET } });
  fireEvent.click(within(card).getByRole("button", { name: "Save key" }));
  await waitFor(() => {
    expect(sent(calls, "PUT", "/api/profiles/main/settings/ai/providers/claude/key")).toEqual([
      { key: SECRET },
    ]);
  });
  await waitFor(() => {
    expect(input).toHaveValue("");
  });
  fireEvent.click(within(card).getByRole("button", { name: "Test connection" }));
  expect(await within(card).findByTestId("test-result")).toHaveTextContent("Connected: m1-2026");
});

test("SETTINGS_6 without a keyring the page explains the environment variable", async () => {
  setup({}, false);
  renderApp("/settings?profile=main");
  const page = await screen.findByTestId("settings-ai");
  expect(within(page).getAllByTestId("no-keyring")).toHaveLength(2);
  expect(within(page).queryByLabelText(/API key/)).toBeNull();
});

test("SETTINGS_10 a new remote host is saved only after the user confirms it", async () => {
  let puts = 0;
  const { calls } = setup({
    "PUT /api/profiles/main/settings/ai": () => {
      puts += 1;
      if (puts > 1) return view();
      return {
        status: 409,
        body: {
          error: {
            code: "confirm_hosts",
            message: "album data would go to a new host",
            details: [{ host: "llm.example.net", providers: ["nas"] }],
          },
        },
      };
    },
  });
  renderApp("/settings?profile=main");
  const page = await screen.findByTestId("settings-ai");
  fireEvent.change(within(page).getAllByLabelText("Server URL")[1] as HTMLElement, {
    target: { value: "https://llm.example.net/v1" },
  });
  fireEvent.click(within(page).getByRole("button", { name: "Save" }));
  const ask = await screen.findByTestId("settings-confirm-hosts");
  expect(ask).toHaveTextContent("llm.example.net");
  expect(ask).toHaveTextContent("nas");
  expect(screen.queryByTestId("settings-conflict")).toBeNull();
  fireEvent.click(within(ask).getByRole("button", { name: "Send album data to these hosts" }));
  await waitFor(() => {
    expect(sent(calls, "PUT", "/api/profiles/main/settings/ai")).toHaveLength(2);
  });
  const [first, second] = sent(calls, "PUT", "/api/profiles/main/settings/ai") as {
    confirm_hosts?: string[];
  }[];
  expect(first?.confirm_hosts ?? []).toEqual([]);
  expect(second?.confirm_hosts).toEqual(["llm.example.net"]);
  await waitFor(() => {
    expect(screen.queryByTestId("settings-confirm-hosts")).toBeNull();
  });
});

const BUILTIN = [
  { name: "Discogs", url: "https://www.discogs.com/search/?q={artist}&type=artist" },
  { name: "RateYourMusic", url: "https://rateyourmusic.com/search?searchterm={artist}" },
  { name: "Last.fm", url: "https://www.last.fm/search/artists?q={artist}" },
];

function linksView(values: Record<string, unknown>): S["SettingsView"] {
  return {
    section: "search_links",
    title: "Search links",
    base_hash: "a".repeat(64),
    schema: {},
    values,
  };
}

function linksSetup() {
  const loaded = linksView({
    covers: {
      links: [{ name: "Google Images", url: "https://g.example/?q={query}" }],
      default: true,
      builtin: true,
    },
    choices: { artist: { links: BUILTIN, default: true, builtin: true } },
  });
  return mockApi({
    "GET /api/profiles": () => PROFILES,
    "GET /api/profiles/main/settings": () => [
      { id: "ai", title: "AI" },
      { id: "search_links", title: "Search links" },
    ],
    "GET /api/profiles/main/settings/ai": () => view(),
    "GET /api/profiles/main/settings/search_links": () => loaded,
    "PUT /api/profiles/main/settings/search_links": (c) =>
      linksView((c.body as { values: Record<string, unknown> }).values),
  });
}

type Put = { values: { choices: Record<string, { links: { name: string }[]; default: boolean }> } };

async function openLinks() {
  renderApp("/settings?profile=main");
  fireEvent.click(await screen.findByRole("tab", { name: "Search links" }));
  return screen.findByTestId("settings-search-links");
}

test("SEARCH_LINKS_8_9 remove a default, mark it overridden, then restore defaults", async () => {
  const { calls } = linksSetup();
  const page = await openLinks();
  const list = within(page).getAllByTestId("search-link-list")[1] as HTMLElement;
  expect(within(list).getByTestId("search-links-default")).toBeInTheDocument();
  fireEvent.click(within(list).getByRole("button", { name: "Remove RateYourMusic" }));
  expect(within(list).queryByTestId("search-links-default")).toBeNull();
  fireEvent.click(within(page).getByRole("button", { name: "Save" }));
  await waitFor(() => {
    expect(sent(calls, "PUT", "/api/profiles/main/settings/search_links")).toHaveLength(1);
  });
  const body = sent(calls, "PUT", "/api/profiles/main/settings/search_links")[0] as Put;
  expect(body.values.choices.artist?.default).toBe(false);
  expect(body.values.choices.artist?.links.map((l) => l.name)).toEqual(["Discogs", "Last.fm"]);
  const after = within(page).getAllByTestId("search-link-list")[1] as HTMLElement;
  fireEvent.click(await within(after).findByRole("button", { name: "Restore defaults" }));
  expect(
    within(after).getByText("The built-in entries come back when you save."),
  ).toBeInTheDocument();
  fireEvent.click(within(page).getByRole("button", { name: "Save" }));
  await waitFor(() => {
    expect(sent(calls, "PUT", "/api/profiles/main/settings/search_links")).toHaveLength(2);
  });
  const again = sent(calls, "PUT", "/api/profiles/main/settings/search_links")[1] as Put;
  expect(again.values.choices.artist?.default).toBe(true);
});

test("SEARCH_LINKS_8 add a list and a link; a built-in list can't be deleted", async () => {
  const { calls } = linksSetup();
  const page = await openLinks();
  expect(within(page).queryByRole("button", { name: "Delete list" })).toBeNull();
  fireEvent.change(within(page).getByLabelText("New choice list"), { target: { value: "Bad" } });
  expect(within(page).getByRole("button", { name: "Add list" })).toBeDisabled();
  fireEvent.change(within(page).getByLabelText("New choice list"), { target: { value: "labels" } });
  fireEvent.click(within(page).getByRole("button", { name: "Add list" }));
  const labels = within(page).getAllByTestId("search-link-list")[2] as HTMLElement;
  fireEvent.change(within(labels).getByLabelText("Name"), { target: { value: "Discogs" } });
  fireEvent.change(within(labels).getByLabelText("URL template"), {
    target: { value: "https://www.discogs.com/search/?q={query}&type=label" },
  });
  fireEvent.click(within(labels).getByRole("button", { name: "Add" }));
  expect(within(labels).getByRole("button", { name: "Delete list" })).toBeInTheDocument();
  fireEvent.click(within(page).getByRole("button", { name: "Save" }));
  await waitFor(() => {
    expect(sent(calls, "PUT", "/api/profiles/main/settings/search_links")).toHaveLength(1);
  });
  const body = sent(calls, "PUT", "/api/profiles/main/settings/search_links")[0] as Put;
  expect(body.values.choices.labels?.links.map((l) => l.name)).toEqual(["Discogs"]);
});

test("SEARCH_LINKS_8 edit an entry's name and URL in place, and reorder", async () => {
  const { calls } = linksSetup();
  const page = await openLinks();
  const list = within(page).getAllByTestId("search-link-list")[1] as HTMLElement;
  fireEvent.change(within(list).getByLabelText("URL of Discogs"), {
    target: { value: "https://www.discogs.com/search/?q={query}&type=release" },
  });
  fireEvent.change(within(list).getByLabelText("Name of link 1"), {
    target: { value: "Discogs releases" },
  });
  fireEvent.click(within(list).getByRole("button", { name: "Move Last.fm up" }));
  expect(within(list).queryByTestId("search-links-default")).toBeNull();
  fireEvent.click(within(page).getByRole("button", { name: "Save" }));
  await waitFor(() => {
    expect(sent(calls, "PUT", "/api/profiles/main/settings/search_links")).toHaveLength(1);
  });
  const body = sent(calls, "PUT", "/api/profiles/main/settings/search_links")[0] as {
    values: { choices: Record<string, { links: { name: string; url: string }[] }> };
  };
  expect(body.values.choices.artist?.links).toEqual([
    { name: "Discogs releases", url: "https://www.discogs.com/search/?q={query}&type=release" },
    BUILTIN[2],
    BUILTIN[1],
  ]);
});

// -- C-ALBUM-FACTS ALBUM-FACTS-7a --------------------------------------------------------

test("ALBUM_FACTS_7a known artist names: list, filter, add and remove", async () => {
  let names = ["AC/DC", "Simon & Garfunkel"];
  const out = (message: string | null = null) => ({ file: "/b/artist-names.yaml", names, message });
  const { calls } = setup({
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
  renderApp("/settings?profile=main");
  fireEvent.click(await screen.findByRole("tab", { name: "Known artist names" }));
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
