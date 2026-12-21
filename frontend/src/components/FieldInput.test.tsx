import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { useState } from "react";
import { expect, test, vi } from "vitest";
import { newQueryClient, Providers } from "../providers";
import { mockApi } from "../test-utils";
import { FieldInput } from "./FieldInput";

const path = "GET /api/profiles/main/library/values";
function Editor({
  initial = "",
  profile = "main",
  field = "label",
  scope = "album",
}: {
  initial?: string | string[];
  profile?: string;
  field?: string;
  scope?: "album" | "item";
}) {
  const [value, setValue] = useState(initial);
  return (
    <FieldInput profile={profile} field={field} scope={scope} value={value} onChange={setValue} />
  );
}

test("FIELD_SUGGEST_4 FIELD_SUGGEST_6 rules first, no duplicates, then free text without a dropdown", async () => {
  const { calls } = mockApi({
    [path]: ({ search }) =>
      search.get("q") === "pu"
        ? { rule_values: ["Punk", "Pop Punk"], values: ["Punk", "Post-punk"] }
        : { rule_values: [], values: [] },
  });
  render(
    <Providers client={newQueryClient()} env="test">
      <Editor />
    </Providers>,
  );
  const input = screen.getByLabelText("label", { selector: "input" });
  act(() => {
    input.focus();
  });
  fireEvent.change(input, { target: { value: "pu" } });
  expect((await screen.findAllByRole("option")).map((o) => o.textContent)).toEqual([
    "Punk",
    "Pop Punk",
    "Post-punk",
  ]);
  fireEvent.click(screen.getByRole("option", { name: "Punk" }));
  expect(input).toHaveValue("Punk");
  fireEvent.change(input, { target: { value: "new value" } });
  await waitFor(() => {
    expect(calls.at(-1)?.search.get("q")).toBe("new value");
  });
  expect(screen.queryByRole("option")).toBeNull();
  expect(input).toHaveValue("new value");
  expect(calls.every((c) => c.method === "GET")).toBe(true);
});

test("FIELD_SUGGEST_4 late results cannot cross queries, profiles, fields or scope", async () => {
  const client = newQueryClient();
  let resolveSlow!: (response: Response) => void;
  const slow = new Promise<Response>((resolve) => {
    resolveSlow = resolve;
  });
  const { fetchMock, calls } = mockApi({
    [path]: () => ({ rule_values: [], values: ["Rock"] }),
    "GET /api/profiles/other/library/values": ({ search }) => ({
      rule_values: [],
      values: [
        search.get("field") === "title"
          ? "Rock track"
          : search.get("scope") === "item"
            ? "Rock item"
            : "Rock album",
      ],
    }),
  });
  fetchMock.mockImplementationOnce(() => slow);
  const view = (profile: string, field: string, scope: "album" | "item") => (
    <Providers client={client} env="test">
      <Editor profile={profile} field={field} scope={scope} />
    </Providers>
  );
  const { rerender } = render(view("main", "label", "album"));
  const input = screen.getByLabelText("label", { selector: "input" });
  act(() => {
    input.focus();
  });
  await waitFor(() => {
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });
  fireEvent.change(input, { target: { value: "Ro" } });
  await screen.findByRole("option", { name: "Rock" });
  await act(async () => {
    resolveSlow(Response.json({ rule_values: ["Roots"], values: [] }));
    await slow;
  });
  await waitFor(() => {
    expect(client.isFetching()).toBe(0);
  });
  expect(screen.queryByRole("option", { name: "Roots" })).toBeNull();
  expect(screen.getByRole("option", { name: "Rock" })).toBeVisible();
  rerender(view("other", "label", "album"));
  await screen.findByRole("option", { name: "Rock album" });
  rerender(view("other", "label", "item"));
  await screen.findByRole("option", { name: "Rock item" });
  rerender(view("other", "title", "item"));
  await screen.findByRole("option", { name: "Rock track" });
  expect(Object.fromEntries(calls.at(-1)?.search ?? [])).toMatchObject({
    field: "title",
    scope: "item",
    q: "Ro",
  });
});

test("FIELD_SUGGEST_6 a list suggests per entry and also accepts literal free text", async () => {
  mockApi({
    [path]: ({ search }) => ({ rule_values: search.get("q") === "Pu" ? ["Punk"] : [], values: [] }),
  });
  render(
    <Providers client={newQueryClient()} env="test">
      <Editor initial={["Rock"]} field="genres" />
    </Providers>,
  );
  const input = screen.getByLabelText("genres", { selector: "input" });
  act(() => {
    input.focus();
  });
  fireEvent.change(input, { target: { value: "Pu" } });
  fireEvent.click(await screen.findByRole("option", { name: "Punk" }));
  const next = screen.getByLabelText("genres", { selector: "input" });
  fireEvent.change(next, { target: { value: "New; genre" } });
  fireEvent.keyDown(next, { key: "Enter", code: "Enter" });
  for (const name of ["Rock", "Punk", "New; genre"]) expect(screen.getByText(name)).toBeVisible();
});

test.each(["number", "date"] as const)(
  "FIELD_SUGGEST_4 %s fields never request suggestions",
  (kind) => {
    const onChange = vi.fn();
    const { calls } = mockApi({});
    render(
      <Providers client={newQueryClient()} env="test">
        <FieldInput
          profile="main"
          field="typed"
          scope="album"
          kind={kind}
          value=""
          onChange={onChange}
        />
      </Providers>,
    );
    const input = screen.getByRole("textbox");
    act(() => {
      input.focus();
    });
    fireEvent.change(input, { target: { value: "2001" } });
    expect(onChange).toHaveBeenCalledWith("2001");
    expect(calls).toHaveLength(0);
  },
);
