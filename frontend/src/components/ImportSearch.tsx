import { Button, Group, TextInput } from "@mantine/core";
import { useState } from "react";
import { BeetsTerm } from "./BeetsTerm";

/** Release ids from free text: split on commas and whitespace. */
export function parseIds(text: string): string[] {
  return text
    .split(/[\s,]+/)
    .map((s) => s.trim())
    .filter((s) => s !== "");
}

const MBID = /[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/i;

/** The release a pasted Discogs or MusicBrainz URL (or a bare MBID) stands for, as
 * "Discogs 29389726", so the person sees what beets will look up (IMPORT-UI-9). beets
 * itself extracts the ID (`beets.util.id_extractors`); this only mirrors it for display.
 * A bare number gets no label: it could be any source's ID. */
export function idLabel(text: string): string | null {
  const discogs = /discogs\.com\/(?:[^/]+\/)?release\/(\d+)/i.exec(text)?.[1];
  if (discogs) return `Discogs ${discogs}`;
  const mb = MBID.exec(text);
  if (mb && (/musicbrainz\.org\//i.test(text) || text.trim() === mb[0])) {
    return `MusicBrainz ${mb[0].toLowerCase()}`;
  }
  return null;
}

/** What a finished `import_lookup` job's `job.finished` event says, for the person. */
export function lookupOutcome(data: Record<string, unknown>): string {
  if (data.state !== "succeeded") {
    return `Lookup failed: ${typeof data.error === "string" ? data.error : "unknown error"}`;
  }
  const result = data.result as { found?: unknown } | null | undefined;
  const found = typeof result?.found === "number" ? result.found : 0;
  if (found === 0) return "Lookup finished: found nothing.";
  return `Lookup finished: found ${String(found)} ${found === 1 ? "release" : "releases"}.`;
}

/** Search an import decision's folder again by release IDs or by artist and album
 * (IMPORT-UI-9). */
export function Search({
  busy,
  pending,
  onSearch,
}: {
  busy: boolean;
  pending: boolean;
  onSearch: (body: { ids?: string[]; artist?: string; album?: string }) => void;
}) {
  const [ids, setIds] = useState("");
  const [artist, setArtist] = useState("");
  const [album, setAlbum] = useState("");
  return (
    <Group align="flex-end" gap="xs" wrap="wrap">
      <Group align="flex-end" gap="xs">
        <TextInput
          size="xs"
          label={
            <>
              Search by ID (
              <BeetsTerm concept="search_ids" />)
            </>
          }
          placeholder="release ID or URL"
          description={
            parseIds(ids)
              .map((id) => idLabel(id))
              .filter((l) => l !== null)
              .map((l) => `→ ${l}`)
              .join(", ") || undefined
          }
          inputWrapperOrder={["label", "input", "description"]}
          value={ids}
          onChange={(e) => {
            setIds(e.currentTarget.value);
          }}
          w={220}
        />
        <Button
          size="xs"
          variant="light"
          disabled={busy || parseIds(ids).length === 0}
          loading={pending}
          onClick={() => {
            onSearch({ ids: parseIds(ids) });
          }}
        >
          Search by ID
        </Button>
      </Group>
      <Group align="flex-end" gap="xs">
        <TextInput
          size="xs"
          label="Artist"
          value={artist}
          onChange={(e) => {
            setArtist(e.currentTarget.value);
          }}
          w={150}
        />
        <TextInput
          size="xs"
          label="Album"
          value={album}
          onChange={(e) => {
            setAlbum(e.currentTarget.value);
          }}
          w={150}
        />
        <Button
          size="xs"
          variant="light"
          disabled={busy || (artist.trim() === "" && album.trim() === "")}
          loading={pending}
          onClick={() => {
            onSearch({ artist: artist.trim() || undefined, album: album.trim() || undefined });
          }}
        >
          Search by artist and album
        </Button>
      </Group>
    </Group>
  );
}
