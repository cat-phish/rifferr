import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { RouterProvider, createMemoryRouter } from "react-router";
import { type MockInstance, beforeEach, expect, test, vi } from "vitest";
import { Providers, newQueryClient } from "../providers";
import { err, mockApi } from "../test-utils";
import { NowPlayingProvider, ReviewPlayer, trackList } from "./ReviewPlayer";

const LIBRARY = "GET /api/profiles/main/library";

function album(
  id: string,
  titles: string[],
  { albumartist, artists }: { albumartist?: string; artists?: string[] } = {},
) {
  return {
    albums: [
      {
        id,
        path: "/m",
        fields: albumartist === undefined ? {} : { albumartist },
        // Reversed, so the test sees the player sort by disc and track (REVIEW-AUDIO-2).
        items: titles
          .map((title, n) => ({
            id: `${id}-i${String(n + 1)}`,
            path: "/m",
            fields: { title, track: n + 1, disc: 1, length: 200 + n, artist: artists?.[n] },
          }))
          .reverse(),
      },
    ],
    album_fields: [],
    item_fields: [],
    truncated: false,
  };
}

let playSpy: MockInstance<HTMLMediaElement["play"]>;

beforeEach(() => {
  // jsdom has no media playback: play/pause just fire their events.
  playSpy = vi.spyOn(HTMLMediaElement.prototype, "play").mockImplementation(function (
    this: HTMLMediaElement,
  ) {
    Object.defineProperty(this, "paused", { configurable: true, value: false });
    this.dispatchEvent(new Event("play"));
    return Promise.resolve();
  });
  // jsdom has no load(); the player calls it to let go of a stream. Like a browser, load()
  // drops the "pause" event that pause() queued just before it.
  let pauseQueued: ReturnType<typeof setTimeout> | undefined;
  vi.spyOn(HTMLMediaElement.prototype, "load").mockImplementation(() => {
    clearTimeout(pauseQueued);
  });
  vi.spyOn(HTMLMediaElement.prototype, "pause").mockImplementation(function (
    this: HTMLMediaElement,
  ) {
    Object.defineProperty(this, "paused", { configurable: true, value: true });
    pauseQueued = setTimeout(() => this.dispatchEvent(new Event("pause")));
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

const transcoded = (n: number) => new URL(audioOf(n).src).searchParams.get("transcode") === "1";

async function failOnce(path: string, answers: Parameters<typeof mockApi>[0]) {
  mockApi({ [LIBRARY]: () => album("a1", ["Odd", "Next"]), ...answers });
  show(["a1"]);
  fireEvent.click(within(0, "review-player-play"));
  await waitFor(() => {
    expect(audioOf(0).src).toContain(path);
  });
  act(() => {
    audioOf(0).dispatchEvent(new Event("error"));
  });
}

test("REVIEW_AUDIO_8_decode_error_retries_the_track_once_with_transcode", async () => {
  // The original answers (206), so the browser couldn't decode it.
  await failOnce("a1-i1", { "GET /api/items/a1-i1/audio": () => ({ status: 206, body: "x" }) });
  await waitFor(() => {
    expect(transcoded(0)).toBe(true);
  });
  expect(audioOf(0).src).toContain("a1-i1");
  expect(within(0, "review-player-track").textContent).toBe("1. Odd");
});

test("REVIEW_AUDIO_9_seeking_a_transcoded_track_restarts_it_with_start", async () => {
  await failOnce("a1-i1", { "GET /api/items/a1-i1/audio": () => ({ status: 206, body: "x" }) });
  await waitFor(() => {
    expect(transcoded(0)).toBe(true);
  });
  fireEvent.click(within(0, "review-player-skip"));
  expect(new URL(audioOf(0).src).searchParams.get("start")).toBe("30.000");
  expect(within(0, "review-player-time").textContent).toBe("0:30 / 3:20");
});

test("REVIEW_AUDIO_11_no_transcoder_shows_cant_play_and_skips", async () => {
  await failOnce("a1-i1", {
    "GET /api/items/a1-i1/audio": (c) =>
      c.search.get("transcode") === "1" ? err(501, "no_transcoder") : { status: 206, body: "x" },
  });
  await waitFor(() => {
    expect(transcoded(0)).toBe(true);
  });
  act(() => {
    audioOf(0).dispatchEvent(new Event("error"));
  });
  await waitFor(() => {
    expect(audioOf(0).src).toContain("a1-i2");
  });
  expect(transcoded(0)).toBe(false); // the next track starts as is again
  expect(within(0, "review-player-problems").textContent).toBe(
    "1. Odd: can't play in this browser",
  );
});

test("REVIEW_AUDIO_10_a_429_is_retried_once_after_two_seconds", async () => {
  await failOnce("a1-i1", {
    "GET /api/items/a1-i1/audio": (c) =>
      c.search.get("transcode") === "1"
        ? err(429, "too_many_transcodes")
        : { status: 206, body: "x" },
  });
  await waitFor(() => {
    expect(transcoded(0)).toBe(true);
  });
  const play = playSpy;
  act(() => {
    audioOf(0).dispatchEvent(new Event("error"));
  });
  const before = play.mock.calls.length;
  await new Promise((r) => setTimeout(r, 1500));
  expect(play.mock.calls.length).toBe(before); // still waiting
  await waitFor(() => {
    expect(play.mock.calls.length).toBe(before + 1);
  });
  expect(transcoded(0)).toBe(true);
  act(() => {
    audioOf(0).dispatchEvent(new Event("error")); // a second 429: give up on this track
  });
  await waitFor(() => {
    expect(audioOf(0).src).toContain("a1-i2");
  });
});

test("REVIEW_AUDIO_3_first_tap_unlocks_audio_and_a_refused_start_says_so", async () => {
  mockApi({ [LIBRARY]: () => album("a1", ["One"]) });
  const play = playSpy;
  const srcs: string[] = [];
  play.mockImplementation(function (this: HTMLMediaElement) {
    srcs.push(this.src);
    // Like iOS Safari: only the play started inside the tap is allowed.
    return srcs.length === 1
      ? Promise.resolve()
      : Promise.reject(new DOMException("needs a tap", "NotAllowedError"));
  });
  show(["a1"]);
  fireEvent.click(within(0, "review-player-play"));
  // Played synchronously, inside the tap, from the page's own origin: the CSP (media-src
  // 'self') blocks a data: URL, so the unlock never happened (B-230).
  expect(srcs[0]).toMatch(/^http:\/\/[^/]+\/silence\.wav$/);
  await waitFor(() => {
    expect(within(0, "review-player-track").textContent).toBe(
      "The browser blocked playback: press play again",
    );
  });
  expect(srcs[1]).toContain("/api/items/a1-i1/audio");
});

const pauseLabel = (n: number) => within(n, "review-player-play").getAttribute("aria-label");

async function playing(n: number, path: string) {
  await waitFor(() => {
    expect(audioOf(n).src).toContain(path);
  });
  expect(pauseLabel(n)).toBe("Pause");
}

test("REVIEW_AUDIO_3_next_prev_and_skip_keep_playing", async () => {
  mockApi({ [LIBRARY]: () => album("a1", ["One", "Two"]) });
  show(["a1"]);
  fireEvent.click(within(0, "review-player-play"));
  await playing(0, "a1-i1");
  const plays = playSpy.mock.calls.length;
  fireEvent.click(within(0, "review-player-next"));
  await playing(0, "a1-i2");
  fireEvent.click(within(0, "review-player-prev"));
  await playing(0, "a1-i1");
  expect(playSpy.mock.calls.length).toBe(plays + 2); // each new source is started again
  fireEvent.click(within(0, "review-player-skip"));
  expect(pauseLabel(0)).toBe("Pause");
  expect(audioOf(0).currentTime).toBe(30);
});

test("REVIEW_AUDIO_3_pause_lets_go_of_the_stream_and_play_resumes_where_it_was", async () => {
  mockApi({ [LIBRARY]: () => album("a1", ["One", "Two"]) });
  show(["a1"]);
  fireEvent.click(within(0, "review-player-play"));
  await playing(0, "a1-i1");
  fireEvent.click(within(0, "review-player-skip"));
  fireEvent.click(within(0, "review-player-play")); // pause
  expect(pauseLabel(0)).toBe("Play");
  // B-230: a paused element keeps its HTTP connection open (Firefox); a few of them use up
  // the browser's connections to the server and the next request never starts.
  expect(audioOf(0).getAttribute("src")).toBeNull();
  expect(within(0, "review-player-time").textContent).toBe("0:30 / 3:20");
  fireEvent.click(within(0, "review-player-play"));
  await playing(0, "a1-i1");
  expect(new URL(audioOf(0).src).hash).toBe("#t=30.000");
});

test("REVIEW_AUDIO_4_a_player_paused_by_another_lets_go_of_its_stream", async () => {
  mockApi({ [LIBRARY]: (c) => album(c.search.get("album") ?? "", ["Track"]) });
  show(["a1", "a2"]);
  fireEvent.click(within(0, "review-player-play"));
  await playing(0, "a1-i1");
  fireEvent.click(within(1, "review-player-play"));
  await playing(1, "a2-i1");
  expect(pauseLabel(0)).toBe("Play");
  expect(audioOf(0).getAttribute("src")).toBeNull();
});

test("REVIEW_AUDIO_9_a_paused_transcoded_track_resumes_with_start", async () => {
  await failOnce("a1-i1", { "GET /api/items/a1-i1/audio": () => ({ status: 206, body: "x" }) });
  await waitFor(() => {
    expect(transcoded(0)).toBe(true);
  });
  fireEvent.click(within(0, "review-player-skip"));
  fireEvent.click(within(0, "review-player-play")); // pause: ends the ffmpeg process
  expect(audioOf(0).getAttribute("src")).toBeNull();
  fireEvent.click(within(0, "review-player-play"));
  await waitFor(() => {
    expect(new URL(audioOf(0).src).searchParams.get("start")).toBe("30.000");
  });
  expect(transcoded(0)).toBe(true);
});

const toggle = (n: number) => within(n, "review-player-tracks-toggle");
const rows = (n: number) => [
  ...(players()[n]?.querySelectorAll<HTMLElement>('[data-testid="review-player-row"]') ?? []),
];
const row = (n: number, at: number) => rows(n)[at] as HTMLElement;

test("REVIEW_AUDIO_12_track_list_starts_collapsed_and_loads_once_without_audio", async () => {
  const { calls } = mockApi({
    [LIBRARY]: () =>
      album("a1", ["One", "Two"], { albumartist: "Band", artists: ["Band", "Band feat. X"] }),
  });
  show(["a1"]);
  expect(toggle(0).getAttribute("aria-expanded")).toBe("false");
  expect(rows(0)).toEqual([]);
  expect(calls).toEqual([]);
  fireEvent.click(toggle(0));
  await waitFor(() => {
    expect(rows(0)).toHaveLength(2);
  });
  expect(toggle(0).getAttribute("aria-expanded")).toBe("true");
  expect(audioOf(0).getAttribute("src")).toBeNull(); // expanding requests no audio
  expect(playSpy).not.toHaveBeenCalled();
  expect(rows(0).map((r) => r.textContent)).toEqual(["1. One3:20", "2. TwoBand feat. X3:21"]);
  fireEvent.click(within(0, "review-player-play"));
  await playing(0, "a1-i1");
  expect(calls.filter((c) => c.path === "/api/profiles/main/library")).toHaveLength(1);
});

test("REVIEW_AUDIO_12_track_artist_only_where_it_differs", () => {
  const item = (id: string, track: number, artist?: string) => ({
    id,
    path: "/m",
    fields: { track, title: id, ...(artist === undefined ? {} : { artist }) },
  });
  const artists = (items: ReturnType<typeof item>[], albumartist?: string) =>
    trackList(items, albumartist).map((t) => t.artist);
  // Same as the album artist: hidden; different: shown.
  expect(artists([item("a", 1, "Band"), item("b", 2, "Guest")], "Band")).toEqual([null, "Guest"]);
  // A compilation: every credited artist except one equal to the album artist.
  expect(
    artists(
      [item("a", 1, "The Specials"), item("b", 2, "Madness"), item("c", 3, "Various Artists")],
      "Various Artists",
    ),
  ).toEqual(["The Specials", "Madness", null]);
  // No album artist: shown only when the tracks' artists differ.
  expect(artists([item("a", 1, "X"), item("b", 2, "Y")])).toEqual(["X", "Y"]);
  expect(artists([item("a", 1, "X"), item("b", 2, "X")])).toEqual([null, null]);
  expect(artists([item("a", 1), item("b", 2)], "")).toEqual([null, null]);
});

test("REVIEW_AUDIO_13_choosing_a_row_plays_it_from_the_start_and_pauses_the_other", async () => {
  mockApi({ [LIBRARY]: (c) => album(c.search.get("album") ?? "", ["One", "Two", "Three"]) });
  show(["a1", "a2"]);
  fireEvent.click(within(1, "review-player-play"));
  await playing(1, "a2-i1");
  fireEvent.click(toggle(0));
  await waitFor(() => {
    expect(rows(0)).toHaveLength(3);
  });
  fireEvent.click(row(0, 1));
  await playing(0, "a1-i2");
  expect(new URL(audioOf(0).src).hash).toBe("");
  expect(within(0, "review-player-time").textContent).toBe("0:00 / 3:21");
  expect(rows(0).map((r) => r.getAttribute("aria-current"))).toEqual([null, "true", null]);
  expect(pauseLabel(1)).toBe("Play");
});

test("REVIEW_AUDIO_13_rows_show_missing_and_cant_play_marks", async () => {
  mockApi({
    [LIBRARY]: () => album("a1", ["Gone", "Odd", "Fine"]),
    "GET /api/items/a1-i1/audio": () => err(404, "not_found"),
    "GET /api/items/a1-i2/audio": (c) =>
      c.search.get("transcode") === "1" ? err(501, "no_transcoder") : { status: 206, body: "x" },
  });
  show(["a1"]);
  fireEvent.click(toggle(0));
  await waitFor(() => {
    expect(rows(0)).toHaveLength(3);
  });
  fireEvent.click(row(0, 0));
  await playing(0, "a1-i1");
  act(() => {
    audioOf(0).dispatchEvent(new Event("error"));
  });
  await waitFor(() => {
    expect(audioOf(0).src).toContain("a1-i2");
  });
  act(() => {
    audioOf(0).dispatchEvent(new Event("error"));
  });
  await waitFor(() => {
    expect(transcoded(0)).toBe(true);
  });
  act(() => {
    audioOf(0).dispatchEvent(new Event("error"));
  });
  await waitFor(() => {
    expect(audioOf(0).src).toContain("a1-i3");
  });
  expect(row(0, 0).textContent).toContain("missing");
  expect(row(0, 1).textContent).toContain("can't play in this browser");
  expect(row(0, 2).textContent).not.toContain("missing");
});
