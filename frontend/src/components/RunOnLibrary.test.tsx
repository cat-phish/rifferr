import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { expect, test } from "vitest";
import type { components } from "../api/schema";
import { currentLocation, mockApi, renderApp } from "../test-utils";
import { fillVars } from "./StartRun";

type S = components["schemas"];
const PROFILES = [{ name: "main", backend: "beets", vars: [], secrets: [], error: null }];

function summary(name: string, on: boolean): S["ScriptSummary"] {
  return { name, file: `${name}.yaml`, sha256: "a", valid: true, errors: [], run_on_library: on };
}

function page(matched: number): S["LibraryPage"] {
  return {
    albums: [],
    album_fields: [],
    item_fields: [],
    truncated: matched > 1,
    matched,
    offset: 0,
  };
}

test("IN_PLACE_10 Run on library is switched on per script, then asks for a query", async () => {
  let on = false;
  const { calls } = mockApi({
    "GET /api/profiles": () => PROFILES,
    "GET /api/profiles/main/scripts": () => [summary("ep", on), summary("risky", false)],
    "PUT /api/profiles/main/scripts/ep/run-on-library": (call) => {
      on = (call.body as { enabled: boolean }).enabled;
      return { ...summary("ep", on), text: "" };
    },
    "GET /api/profiles/main/library": () => page(250),
    "POST /api/profiles/main/scripts/ep/run-on-library": () => ({ id: "R7" }),
    "GET /api/runs/R7": () => ({}),
  });
  renderApp("/scripts?profile=main");
  await screen.findByTestId("scripts");
  expect(screen.queryByTestId("run-on-library-ep")).toBeNull(); // off by default
  fireEvent.click(screen.getByTestId("run-on-library-switch-ep"));
  fireEvent.click(await screen.findByTestId("run-on-library-ep"));
  expect(screen.queryByTestId("run-on-library-risky")).toBeNull(); // only the one switched on
  fireEvent.change(screen.getByTestId("run-on-library-query"), {
    target: { value: "albumtype:ep" },
  });
  expect(await screen.findByTestId("match-count")).toHaveTextContent(
    "250 albums match; this run takes the first 200.",
  );
  fireEvent.click(screen.getByTestId("run-on-library-start"));
  await waitFor(() => {
    expect(currentLocation()).toMatch(/^\/runs\/R7/);
  });
  const started = calls.find((c) => c.method === "POST");
  expect(started?.body).toEqual({ query: "albumtype:ep", limit: 200, all: false });
});

test("IN_PLACE_9 Start run of an in-place workflow shows the match count", async () => {
  const wf: S["WorkflowDetail"] = {
    name: "tidy",
    path: "/w/tidy.yaml",
    sha256: "abc",
    valid: true,
    trusted: true,
    vars: [{ name: "query", description: null, default: "^rf_tidied::.", profile_value: null }],
    missing_vars: [],
    yaml: "",
    errors: [],
    called: [],
    steps: [
      { id: "select", uses: "library.select", may_wait: false, select_query: "{{ vars.query }}" },
    ],
  };
  const { calls } = mockApi({
    "GET /api/profiles": () => PROFILES,
    "GET /api/review": () => [],
    "GET /api/workflows": () => [wf],
    "GET /api/workflows/tidy": () => wf,
    "GET /api/profiles/main/inbox": () => [],
    "GET /api/pipeline": () => ({ lanes: [], starting: [] }),
    "GET /api/profiles/main/library": () => page(12),
  });
  renderApp("/workflows/tidy?profile=main&tab=details");
  fireEvent.click(await screen.findByTestId("start-run-open"));
  const form = await screen.findByTestId("start-dialog");
  expect(await within(form).findByTestId("match-count")).toHaveTextContent("12 albums match.");
  expect(within(form).queryByText("Input folder")).toBeNull();
  const asked = calls.find((c) => c.path === "/api/profiles/main/library");
  expect(asked?.search.get("query")).toBe("^rf_tidied::.");
  expect(asked?.search.get("include_items")).toBe("false");
  expect(asked?.search.get("include_art_hash")).toBe("false");
});

test("fillVars fills vars and gives up on other expressions", () => {
  expect(fillVars("{{ vars.q }} added+", () => "x")).toBe("x added+");
  expect(fillVars("{{ run.input }}", () => "x")).toBeNull();
});
