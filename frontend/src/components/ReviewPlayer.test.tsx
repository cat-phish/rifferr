import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { RouterProvider, createMemoryRouter } from "react-router";
import { beforeEach, expect, test, vi } from "vitest";
import { Providers, newQueryClient } from "../providers";
import { err, mockApi } from "../test-utils";
import { NowPlayingProvider, ReviewPlayer, trackList } from "./ReviewPlayer";

const LIBRARY = "GET /api/profiles/main/library";

function album(id: string, titles: string[]) {
  return {
    albums: [
      {
        id,
        path: "/m",
        fields: {},
        // Reversed, so the test sees the player sort by disc and track (REVIEW-AUDIO-2).
        items: titles
          .map((title, n) => ({
            id: `${id}-i${String(n + 1)}`,
            path: "/m",
            fields: { title, track: n + 1, disc: 1 },
          }))
          .reverse(),
      },
    ],
    album_fields: [],
    item_fields: [],
    truncated: false,
  };
}

beforeEach(() => {
  // jsdom has no media playback: play/pause just fire their events.
  vi.spyOn(HTMLMediaElement.prototype, "play").mockImplementation(function (
    this: HTMLMediaElement,
  ) {
    Object.defineProperty(this, "paused", { configurable: true, value: false });
    this.dispatchEvent(new Event("play"));
    return Promise.resolve();
  });
  vi.spyOn(HTMLMediaElement.prototype, "pause").mockImplementation(function (
    this: HTMLMediaElement,
  ) {
    Object.defineProperty(this, "paused", { configurable: true, value: true });
    this.dispatchEvent(new Event("pause"));
  });
});

function show(albums: string[]) {
  const router = createMemoryRouter(
    [
      {
        path: "*",
        element: (
          <NowPlayingProvider>
            {albums.map((a) => (
              <ReviewPlayer key={a} profile="main" albumId={a} />
            ))}
          </NowPlayingProvider>
        ),
      },
    ],
    { initialEntries: ["/?profile=main"] },
  );
  render(
    <Providers client={newQueryClient()} env="test">
      <RouterProvider router={router} />
    </Providers>,
  );
}

const players = () => screen.getAllByTestId("review-player");
const audioOf = (n: number) => players()[n]?.querySelector("audio") as HTMLAudioElement;
const within = (n: number, id: string) =>
  players()[n]?.querySelector(`[data-testid="${id}"]`) as HTMLElement;

test("REVIEW_AUDIO_2_track_list_loads_only_on_first_play_in_track_order", async () => {
  const { calls } = mockApi({ [LIBRARY]: () => album("a1", ["Sick Boy", "Slit Your Own Throat"]) });
  show(["a1"]);
  expect(calls).toEqual([]); // opening a card loads nothing
  expect(audioOf(0).getAttribute("src")).toBeNull();
  fireEvent.click(within(0, "review-player-play"));
  await waitFor(() => {
    expect(within(0, "review-player-track").textContent).toBe("1. Sick Boy");
  });
  const call = calls.find((c) => c.path === "/api/profiles/main/library");
  expect(call?.search.get("album")).toBe("a1");
  expect(call?.search.get("include_items")).toBe("true");
  expect(call?.search.get("include_art_hash")).toBe("false");
  expect(audioOf(0).src).toContain("/api/items/a1-i1/audio?profile=main");
});

test("REVIEW_AUDIO_3_next_track_on_end_and_stop_after_the_last", async () => {
  mockApi({ [LIBRARY]: () => album("a1", ["One", "Two"]) });
  show(["a1"]);
  fireEvent.click(within(0, "review-player-play"));
  await waitFor(() => {
    expect(audioOf(0).src).toContain("a1-i1");
  });
  fireEvent.click(within(0, "review-player-next"));
  expect(within(0, "review-player-track").textContent).toBe("2. Two");
  fireEvent.click(within(0, "review-player-prev"));
  expect(within(0, "review-player-track").textContent).toBe("1. One");
  act(() => {
    audioOf(0).dispatchEvent(new Event("ended"));
  });
  expect(audioOf(0).src).toContain("a1-i2");
  act(() => {
    audioOf(0).dispatchEvent(new Event("ended"));
  });
  expect(within(0, "review-player-play").getAttribute("aria-label")).toBe("Play");
  expect(audioOf(0).src).toContain("a1-i2");
});

test("REVIEW_AUDIO_4_starting_a_player_pauses_the_other", async () => {
  mockApi({
    "GET /api/profiles/main/library": (c) => album(c.search.get("album") ?? "", ["Track"]),
  });
  show(["a1", "a2"]);
  fireEvent.click(within(0, "review-player-play"));
  await waitFor(() => {
    expect(within(0, "review-player-play").getAttribute("aria-label")).toBe("Pause");
  });
  fireEvent.click(within(1, "review-player-play"));
  await waitFor(() => {
    expect(within(1, "review-player-play").getAttribute("aria-label")).toBe("Pause");
  });
  expect(within(0, "review-player-play").getAttribute("aria-label")).toBe("Play");
});

test("REVIEW_AUDIO_5_a_404_track_shows_missing_and_is_skipped", async () => {
  mockApi({
    [LIBRARY]: () => album("a1", ["Gone", "Here"]),
    "GET /api/items/a1-i1/audio": () => err(404, "not_found"),
  });
  show(["a1"]);
  fireEvent.click(within(0, "review-player-play"));
  await waitFor(() => {
    expect(audioOf(0).src).toContain("a1-i1");
  });
  act(() => {
    audioOf(0).dispatchEvent(new Event("error"));
  });
  await waitFor(() => {
    expect(audioOf(0).src).toContain("a1-i2");
  });
  expect(within(0, "review-player-problems").textContent).toBe("1. Gone: missing");
  expect(within(0, "review-player-track").textContent).toBe("2. Here");
});

test("REVIEW_AUDIO_2_track_labels_sort_by_disc_then_track", () => {
  const item = (id: string, disc: number, track: number) => ({
    id,
    path: "/m",
    fields: { disc, track, title: id },
  });
  expect(
    trackList([item("b", 2, 1), item("a", 1, 2), item("c", 1, 1)]).map((t) => t.label),
  ).toEqual(["1. c", "2. a", "1. b"]);
});
