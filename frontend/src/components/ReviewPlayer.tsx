import {
  ActionIcon,
  Button,
  Group,
  Slider,
  Stack,
  Text,
  Tooltip,
  UnstyledButton,
} from "@mantine/core";
import {
  type ReactNode,
  createContext,
  useCallback,
  useContext,
  useEffect,
  useId,
  useMemo,
  useRef,
  useState,
} from "react";
import { api, ok } from "../api/client";
import type { ItemSnapshot } from "../lib/grid";

/**
 * A small player for an album's tracks on a review card (F-REVIEW-AUDIO). It loads the
 * track list on first play or when the Tracks list is opened (REVIEW-AUDIO-2, -12), streams
 * each item from
 * `GET /api/items/{item_id}/audio` (REVIEW-AUDIO-6) and plays one card at a time on the
 * page (REVIEW-AUDIO-4).
 */

interface NowPlayingValue {
  current: string | null;
  claim: (player: string | null) => void;
}

const NowPlaying = createContext<NowPlayingValue>({ current: null, claim: () => undefined });

/** The page's one "now playing" state: starting a player pauses any other (REVIEW-AUDIO-4). */
export function NowPlayingProvider({ children }: { children: ReactNode }) {
  const [current, setCurrent] = useState<string | null>(null);
  const value = useMemo(() => ({ current, claim: setCurrent }), [current]);
  return <NowPlaying.Provider value={value}>{children}</NowPlaying.Provider>;
}

export interface Track {
  id: string;
  label: string;
  /** Seconds, from the item's `length`; a transcoded stream has no duration of its own. */
  length: number | null;
  /** The track artist, only where the list should show it (REVIEW-AUDIO-12). */
  artist: string | null;
}

/** Problems shown next to a track the player skipped (REVIEW-AUDIO-5). */
export type TrackProblem = "missing" | "unplayable";

function num(value: unknown): number {
  return typeof value === "number" ? value : Number.MAX_SAFE_INTEGER;
}

function text(value: unknown): string | null {
  return typeof value === "string" && value !== "" ? value : null;
}

/** An album's items in disc and track order, labeled "3. Title" (REVIEW-AUDIO-2, REVIEW-4).
 * A track's artist is kept where it differs from the album artist or, with no album artist,
 * where the tracks' artists differ (REVIEW-AUDIO-12). */
export function trackList(items: readonly ItemSnapshot[], albumArtist?: unknown): Track[] {
  const sorted = [...items].sort(
    (a, b) => num(a.fields.disc) - num(b.fields.disc) || num(a.fields.track) - num(b.fields.track),
  );
  const album = text(albumArtist);
  const mixed = new Set(sorted.map((item) => text(item.fields.artist))).size > 1;
  return sorted.map((item, n) => {
    const track = typeof item.fields.track === "number" ? item.fields.track : n + 1;
    const title = typeof item.fields.title === "string" ? item.fields.title : item.id;
    const length = typeof item.fields.length === "number" ? item.fields.length : null;
    const artist = text(item.fields.artist);
    const shown = album !== null ? (artist === album ? null : artist) : mixed ? artist : null;
    return { id: item.id, label: `${String(track)}. ${title}`, length, artist: shown };
  });
}

/** How the current track is streamed: as is, or as MP3 from `start` (REVIEW-AUDIO-8, -9).
 * The original file resumes at `start` with a `#t=` media fragment, so `currentTime` already
 * counts from the file's start; only a transcoded stream's time is offset by `start`. */
interface Stream {
  transcode: boolean;
  start: number;
}

const ORIGINAL: Stream = { transcode: false, start: 0 };
/** Seconds to wait after `429` before the one retry (REVIEW-AUDIO-10, `Retry-After: 2`). */
export const RETRY_AFTER_MS = 2000;

/** 10 ms of silence (`public/silence.wav`). Playing it inside the tap unlocks the element on
 * iOS Safari, which refuses `play()` that isn't started by a tap; the real track starts after
 * the track list has loaded. It is a same-origin file because the CSP (`media-src 'self'`)
 * blocks a `data:` URL. */
const SILENCE = "/silence.wav";

export function audioUrl(profile: string, itemId: string, stream: Stream = ORIGINAL): string {
  const query = new URLSearchParams({ profile });
  if (stream.transcode) query.set("transcode", "1");
  if (stream.transcode && stream.start > 0) query.set("start", stream.start.toFixed(3));
  const from = !stream.transcode && stream.start > 0 ? `#t=${stream.start.toFixed(3)}` : "";
  return `/api/items/${encodeURIComponent(itemId)}/audio?${query.toString()}${from}`;
}

function clock(seconds: number): string {
  const s = Number.isFinite(seconds) ? Math.max(0, Math.floor(seconds)) : 0;
  return `${String(Math.floor(s / 60))}:${String(s % 60).padStart(2, "0")}`;
}

/** The HTTP status of a track the `<audio>` element couldn't load (404: missing). */
async function failedStatus(url: string): Promise<number> {
  try {
    const res = await fetch(new URL(url, window.location.origin), {
      headers: { Range: "bytes=0-0" },
      credentials: "same-origin",
    });
    await res.body?.cancel();
    return res.status;
  } catch {
    return 0;
  }
}

export function ReviewPlayer({ profile, albumId }: { profile: string; albumId: string }) {
  const me = useId();
  const { current, claim } = useContext(NowPlaying);
  const audio = useRef<HTMLAudioElement>(null);
  const [tracks, setTracks] = useState<Track[] | null>(null);
  const [loading, setLoading] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  // The browser refused to start without a tap (NotAllowedError): say so, don't look stuck.
  const [blocked, setBlocked] = useState(false);
  const start = useCallback((el: HTMLAudioElement) => {
    el.play().then(
      () => {
        setBlocked(false);
      },
      (err: unknown) => {
        // Other errors (a failed load) arrive as an "error" event.
        if (err instanceof DOMException && err.name === "NotAllowedError") setBlocked(true);
      },
    );
  }, []);
  const [index, setIndex] = useState(0);
  const [playing, setPlaying] = useState(false);
  const [time, setTime] = useState(0);
  const [duration, setDuration] = useState(0);
  const [problems, setProblems] = useState<Record<string, TrackProblem>>({});
  const [stream, setStream] = useState<Stream>(ORIGINAL);
  // Retries already made for the current track: one with transcode, one after a 429.
  const retried = useRef({ transcode: false, busy: false });
  const [open, setOpen] = useState(false);

  /** Pause and let go of the stream (B-230). A paused element keeps its HTTP connection
   * (Firefox) or ffmpeg process open; a few of them use up the browser's connections to the
   * server, and the playing card's next request never starts. Play resumes at `time`. */
  const release = useCallback(() => {
    const el = audio.current;
    if (!el) return;
    el.pause();
    el.removeAttribute("src");
    el.load(); // this drops the queued "pause" event, so say so here
    setPlaying(false);
  }, []);

  // Another player started: pause this one (REVIEW-AUDIO-4).
  useEffect(() => {
    if (current !== me && playing) release();
  }, [current, me, playing, release]);

  const load = useCallback(
    (list: Track[], at: number, autoplay: boolean, how: Stream = ORIGINAL, retry = false) => {
      const el = audio.current;
      const track = list[at];
      if (!el || !track) return;
      if (!retry) retried.current = { transcode: false, busy: false };
      setIndex(at);
      setStream(how);
      setTime(how.start);
      setDuration(0);
      el.src = audioUrl(profile, track.id, how);
      if (autoplay) {
        claim(me);
        start(el);
      }
    },
    [profile, claim, me, start],
  );

  /** The track list, loaded once: on the first play or when the list opens (REVIEW-AUDIO-2). */
  const fetchTracks = async (): Promise<Track[]> => {
    setLoading(true);
    setLoadError(null);
    try {
      const page = ok(
        await api.GET("/api/profiles/{profile}/library", {
          params: {
            path: { profile },
            query: { album: albumId, include_items: true, include_art_hash: false },
          },
        }),
      );
      const album = page.albums.find((a) => a.id === albumId);
      const list = trackList(album?.items ?? [], album?.fields.albumartist);
      setTracks(list);
      if (list.length === 0) setLoadError("no tracks");
      return list;
    } catch (err) {
      setLoadError(err instanceof Error ? err.message : String(err));
      return [];
    } finally {
      setLoading(false);
    }
  };

  const play = async () => {
    const el = audio.current;
    if (!el) return;
    claim(me);
    if (tracks !== null) {
      if (el.src === "") {
        // Never started, or let go of on pause: go on where it was.
        load(tracks, index, true, { transcode: stream.transcode, start: time }, true);
        return;
      }
      start(el);
      return;
    }
    // Unlock the element inside this tap (iOS); the first track plays once the list loads.
    el.src = SILENCE;
    void el.play().catch(() => undefined);
    const list = await fetchTracks();
    if (list.length > 0) load(list, 0, true);
  };

  /** Move to track `at` (keeps playing if it was); past the last track, stop (-3). */
  const go = (at: number, autoplay: boolean) => {
    if (tracks === null) return;
    if (at < 0) at = 0;
    if (at >= tracks.length) {
      audio.current?.pause();
      setPlaying(false);
      return;
    }
    load(tracks, at, autoplay);
  };

  const skip = (track: Track, problem: TrackProblem) => {
    setProblems((p) => ({ ...p, [track.id]: problem }));
    go(index + 1, true);
  };

  const onError = async () => {
    const track = tracks?.[index];
    if (!tracks || !track) return;
    const status = await failedStatus(audioUrl(profile, track.id, stream));
    if (status === 404) {
      skip(track, "missing"); // the file or item is gone (-5)
    } else if (!stream.transcode && !retried.current.transcode) {
      // The file is there, so the browser can't decode it: ask for MP3 once (-8).
      retried.current.transcode = true;
      load(tracks, index, true, { transcode: true, start: 0 }, true);
    } else if (status === 429 && !retried.current.busy) {
      retried.current.busy = true; // the server's cap (-10): wait, then try once more
      window.setTimeout(() => {
        load(tracks, index, true, stream, true);
      }, RETRY_AFTER_MS);
    } else {
      skip(track, "unplayable"); // 501 no_transcoder (-11), or MP3 failed too
    }
  };

  /** Seek to `seconds`; a transcoded stream restarts ffmpeg there (`&start=`, -9). */
  const seek = (seconds: number) => {
    const el = audio.current;
    const track = tracks?.[index];
    if (!el || !tracks || !track) return;
    const end = stream.transcode ? (track.length ?? Infinity) : el.duration || Infinity;
    const to = Math.max(0, Math.min(seconds, end));
    if (stream.transcode) load(tracks, index, playing, { transcode: true, start: to }, true);
    else el.currentTime = to;
    setTime(to);
  };

  const length = tracks?.[index]?.length ?? 0;
  const shownDuration = stream.transcode || !(duration > 0) ? length : duration;

  const track = tracks?.[index];
  return (
    <Stack gap={2} data-testid="review-player" data-album={albumId}>
      <Group gap={6} wrap="nowrap">
        <audio
          ref={audio}
          preload="none"
          data-testid="review-player-audio"
          onPlay={() => {
            setPlaying(true);
          }}
          onPause={() => {
            setPlaying(false);
          }}
          onTimeUpdate={(e) => {
            // Letting go of the stream resets the element to 0: keep the place to resume at.
            if (!e.currentTarget.hasAttribute("src")) return;
            setTime((stream.transcode ? stream.start : 0) + e.currentTarget.currentTime);
          }}
          onDurationChange={(e) => {
            setDuration(e.currentTarget.duration);
          }}
          onEnded={() => {
            go(index + 1, true);
          }}
          onError={() => {
            void onError();
          }}
        />
        <ActionIcon
          variant="subtle"
          size="sm"
          aria-label="Previous track"
          data-testid="review-player-prev"
          disabled={tracks === null || index === 0}
          onClick={() => {
            go(index - 1, playing);
          }}
        >
          ⏮
        </ActionIcon>
        <ActionIcon
          variant="light"
          size="sm"
          aria-label={playing ? "Pause" : "Play"}
          data-testid="review-player-play"
          loading={loading}
          onClick={() => {
            if (playing) release();
            else void play();
          }}
        >
          {playing ? "⏸" : "▶"}
        </ActionIcon>
        <ActionIcon
          variant="subtle"
          size="sm"
          aria-label="Next track"
          data-testid="review-player-next"
          disabled={tracks === null || index >= tracks.length - 1}
          onClick={() => {
            go(index + 1, playing);
          }}
        >
          ⏭
        </ActionIcon>
        <Slider
          w={140}
          size="xs"
          min={0}
          max={shownDuration > 0 && Number.isFinite(shownDuration) ? shownDuration : 1}
          value={time}
          disabled={tracks === null || !(shownDuration > 0)}
          label={clock}
          aria-label="Seek"
          data-testid="review-player-seek"
          onChange={setTime}
          onChangeEnd={seek}
        />
        <Text size="xs" c="dimmed" ff="monospace" data-testid="review-player-time">
          {clock(time)} / {clock(shownDuration)}
        </Text>
        <Tooltip label="Skip ahead 30 seconds">
          <Button
            variant="subtle"
            size="compact-xs"
            data-testid="review-player-skip"
            disabled={tracks === null}
            onClick={() => {
              seek(time + 30);
            }}
          >
            +30 s
          </Button>
        </Tooltip>
        <Text size="xs" truncate data-testid="review-player-track">
          {loadError !== null
            ? `Can't load tracks: ${loadError}`
            : blocked
              ? "The browser blocked playback: press play again"
              : (track?.label ?? "Play album")}
        </Text>
        <ProblemList tracks={tracks} problems={problems} />
        <Button
          variant="subtle"
          size="compact-xs"
          data-testid="review-player-tracks-toggle"
          aria-expanded={open}
          onClick={() => {
            setOpen((o) => !o);
            // Opening the list loads the tracks, but never their audio (REVIEW-AUDIO-2).
            if (tracks === null && !loading) void fetchTracks();
          }}
        >
          Tracks {open ? "▴" : "▾"}
        </Button>
      </Group>
      {open && tracks !== null && (
        <Stack gap={0} data-testid="review-player-tracks">
          {tracks.map((t, n) => (
            <UnstyledButton
              key={t.id}
              data-testid="review-player-row"
              aria-current={playing && n === index ? "true" : undefined}
              onClick={() => {
                load(tracks, n, true); // from 0:00, pausing any other player (-13)
              }}
            >
              <Group
                gap={6}
                wrap="nowrap"
                px={4}
                bg={playing && n === index ? "var(--mantine-color-default-hover)" : undefined}
              >
                <Text size="xs" truncate fw={playing && n === index ? 600 : undefined}>
                  {t.label}
                </Text>
                {t.artist !== null && (
                  <Text size="xs" c="dimmed" truncate>
                    {t.artist}
                  </Text>
                )}
                {problems[t.id] !== undefined && (
                  <Text size="xs" c="red">
                    {problemText(problems[t.id])}
                  </Text>
                )}
                <Text size="xs" c="dimmed" ff="monospace" ml="auto">
                  {t.length === null ? "" : clock(t.length)}
                </Text>
              </Group>
            </UnstyledButton>
          ))}
        </Stack>
      )}
    </Stack>
  );
}

function problemText(problem: TrackProblem | undefined): string {
  return problem === "missing" ? "missing" : "can't play in this browser";
}

function ProblemList({
  tracks,
  problems,
}: {
  tracks: Track[] | null;
  problems: Record<string, TrackProblem>;
}) {
  const skipped = (tracks ?? []).filter((t) => problems[t.id] !== undefined);
  if (skipped.length === 0) return null;
  return (
    <Text size="xs" c="dimmed" data-testid="review-player-problems">
      {skipped.map((t) => `${t.label}: ${problemText(problems[t.id])}`).join(", ")}
    </Text>
  );
}
