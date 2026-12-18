import {
  Alert,
  Anchor,
  Button,
  Grid,
  Group,
  Modal,
  Radio,
  Stack,
  Table,
  Text,
  TextInput,
} from "@mantine/core";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useRef, useState } from "react";
import { api, ok } from "../api/client";
import type { ImportCandidate, ImportDecision, RunEvent } from "../api/types";
import { useAppEventListener } from "../lib/appEvents";
import { minutesSeconds, time } from "../lib/format";
import { basename } from "../lib/paths";
import { webUrl } from "../lib/webUrl";
import { tc } from "../theme";
import { Diff } from "./Diff";
import { useFold } from "./Fold";
import { HeaderActions } from "./HeaderActions";
import { MatchBadge, Penalties, type MatchThresholds } from "./MatchBadge";
import { BeetsTerm } from "./BeetsTerm";
import { NoteField } from "./NoteField";
import { jobOf, useMarkDecided } from "./Decided";
import { EditionPanel, filledSuffixes, suggestedSuffixes } from "./EditionPanel";

type Action = "candidate" | "asis" | "skip" | "keep" | "remove" | "merge";

/** What each duplicate choice does, in beets' terms (IMPORT-UI-3). */
const DUPLICATE_CHOICES: { action: Action; label: string; says: string }[] = [
  { action: "skip", label: "Skip", says: "Don't import the new album." },
  { action: "keep", label: "Keep both", says: "Import it next to the old one." },
  {
    action: "remove",
    label: "Remove old",
    says: "Replace the old album with the new one. Its files in the library are deleted.",
  },
  { action: "merge", label: "Merge", says: "Import the new tracks into the old album." },
];

/** beets' distance as a percentage: 0 % is a perfect match. The card shows similarity
 * instead (UI-REFRESH-6, `similarityPercent`). */
export function distancePercent(distance: number): string {
  return `${(distance * 100).toFixed(1)} %`;
}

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

/** An import decision in the review queue (F-IMPORT-UI IMPORT-UI-15; layout and colors
 * F-UI-REFRESH UI-REFRESH-6 .. -9): candidates on the left, the selected one's track
 * table on the right, the main actions in the item's header. */
export function ImportDecisionView({ decision }: { decision: ImportDecision }) {
  const queryClient = useQueryClient();
  const markDecided = useMarkDecided();
  const candidates = [...(decision.candidates ?? [])].sort((a, b) => a.distance - b.distance);
  const [selected, setSelected] = useState<string | null>(candidates[0]?.id ?? null);
  const [note, setNote] = useState("");
  const [confirmRemove, setConfirmRemove] = useState(false);
  // Typed suffixes win; untouched copies follow the verdict, so an AI answer fills them in.
  const [typed, setTyped] = useState<Record<string, string>>({});
  const suffixes = { ...suggestedSuffixes(decision.edition), ...typed };
  const filled = filledSuffixes(suffixes);
  const chosen = candidates.find((c) => c.id === selected) ?? null;
  const thresholds = decision.match_thresholds ?? null;
  const refresh = () => void queryClient.invalidateQueries({ queryKey: ["review"] });

  const decide = useMutation({
    mutationFn: async (action: Action) =>
      ok(
        await api.POST("/api/imports/{decision_id}/decision", {
          params: { path: { decision_id: decision.id } },
          body: {
            action,
            candidate_id: action === "candidate" ? selected : null,
            note: note.trim() === "" ? null : note.trim(),
            // Only Keep both carries suffixes (EDITION-COMPARE-11), and only filled-in ones.
            ...(action === "keep" && filled !== null ? { suffixes: filled } : {}),
          },
        }),
      ),
    onSuccess: (res) => {
      markDecided(jobOf(res));
      refresh();
    },
  });
  // The lookup's job.finished can arrive before the POST that queued it answers, so
  // every finished job is kept until the answer names one.
  const finishedJobs = useRef(new Map<string, string>());
  const [lookupDone, setLookupDone] = useState<string | null>(null);
  const lookupJob = useRef<string | null>(null);
  useAppEventListener((e: RunEvent) => {
    if (e.type !== "job.finished" || typeof e.data.job_id !== "string") return;
    if (e.data.kind !== "import_lookup") return;
    const outcome = lookupOutcome(e.data);
    finishedJobs.current.set(e.data.job_id, outcome);
    if (e.data.job_id === lookupJob.current) setLookupDone(outcome);
  });
  const lookup = useMutation({
    mutationFn: async (body: { ids?: string[]; artist?: string; album?: string }) =>
      ok(
        await api.POST("/api/imports/{decision_id}/lookup", {
          params: { path: { decision_id: decision.id } },
          body,
        }),
      ),
    onMutate: () => {
      lookupJob.current = null;
      setLookupDone(null);
    },
    onSuccess: (res) => {
      lookupJob.current = res.job_id;
      setLookupDone(finishedJobs.current.get(res.job_id) ?? null);
      refresh();
    },
  });
  const busy = decide.isPending || lookup.isPending;

  return (
    <Stack gap={6} data-testid="import-decision">
      <Group gap="xs" wrap="wrap">
        <Text size="sm" ff="monospace" data-testid="import-path">
          {decision.path}
        </Text>
        {decision.deadline && (
          <Text size="xs" c="dimmed" data-testid="deadline">
            If nobody decides by {time(decision.deadline)}, it will{" "}
            {decision.on_timeout === "asis" && decision.kind === "match" ? "import as-is" : "skip"}{" "}
            automatically.
          </Text>
        )}
      </Group>
      {decision.error && (
        <Alert color="red" data-testid="import-error" p="xs">
          <Group gap="xs" justify="space-between">
            <Text size="sm">{decision.error}</Text>
            <Button
              size="xs"
              variant="light"
              loading={lookup.isPending}
              disabled={busy}
              onClick={() => {
                lookup.mutate({});
              }}
            >
              Look up again
            </Button>
          </Group>
        </Alert>
      )}
      <FolderItems decision={decision} />
      {decision.kind === "duplicate" ? (
        <Stack gap={6}>
          <Duplicates decision={decision} />
          <EditionPanel
            decision={decision}
            suffixes={suffixes}
            onSuffix={(copy, value) => {
              setTyped((t) => ({ ...t, [copy]: value }));
            }}
            disabled={busy || decide.isSuccess}
          />
        </Stack>
      ) : (
        <Grid gap="md">
          <Grid.Col span={{ base: 12, md: chosen ? 5 : 12 }}>
            <Stack gap={6}>
              <Candidates
                candidates={candidates}
                selected={selected}
                onSelect={setSelected}
                thresholds={thresholds}
                lookupProblem={decision.lookup_problem ?? null}
              />
              <Search
                busy={busy}
                pending={lookup.isPending}
                onSearch={(body) => {
                  lookup.mutate(body);
                }}
              />
            </Stack>
          </Grid.Col>
          {chosen && (
            <Grid.Col span={{ base: 12, md: 7 }}>
              <TrackTable candidate={chosen} thresholds={thresholds} />
            </Grid.Col>
          )}
        </Grid>
      )}
      {(decide.error ?? lookup.error) && (
        <Alert color="red">{(decide.error ?? lookup.error)?.message}</Alert>
      )}
      {lookup.isSuccess && (
        <Text size="sm" c="dimmed" data-testid="lookup-sent">
          {lookupDone ??
            "Looking it up; new candidates appear here. It waits for the album being imported now, so it can take a few minutes."}
        </Text>
      )}
      <Group justify="space-between" gap="xs">
        {decide.isSuccess ? <span /> : <NoteField value={note} onChange={setNote} />}
        <Text size="xs" c="dimmed">
          How beets matches albums: <BeetsTerm concept="importer">the beets importer</BeetsTerm>
        </Text>
      </Group>
      <HeaderActions>
        {decide.isSuccess ? (
          <Text size="sm" c="dimmed" data-testid="decision-sent">
            {decide.variables === "skip" ? "Skipping it." : "Importing it."}
          </Text>
        ) : decision.kind === "match" ? (
          <>
            <Button
              size="xs"
              disabled={busy || chosen === null}
              loading={decide.isPending && decide.variables === "candidate"}
              onClick={() => {
                decide.mutate("candidate");
              }}
            >
              Import this match
            </Button>
            <Button
              size="xs"
              variant="light"
              disabled={busy}
              loading={decide.isPending && decide.variables === "asis"}
              onClick={() => {
                decide.mutate("asis");
              }}
            >
              Import as-is
            </Button>
            <Button
              size="xs"
              variant="light"
              color="gray"
              disabled={busy}
              loading={decide.isPending && decide.variables === "skip"}
              onClick={() => {
                decide.mutate("skip");
              }}
            >
              Skip
            </Button>
          </>
        ) : (
          DUPLICATE_CHOICES.map((c) => (
            <Button
              key={c.action}
              size="xs"
              variant={c.action === "skip" ? "light" : "filled"}
              color={c.action === "remove" ? "red" : undefined}
              title={c.says}
              disabled={busy}
              loading={decide.isPending && decide.variables === c.action}
              onClick={() => {
                if (c.action === "remove") setConfirmRemove(true);
                else decide.mutate(c.action);
              }}
            >
              {c.label}
            </Button>
          ))
        )}
      </HeaderActions>
      <Modal
        opened={confirmRemove}
        onClose={() => {
          setConfirmRemove(false);
        }}
        title="Remove the old album?"
      >
        <Stack gap="sm" data-testid="confirm-remove">
          <Text size="sm">
            beets removes the old album from the library and <b>permanently deletes its files</b>{" "}
            inside the library folder. Undo can't bring them back.
          </Text>
          <Duplicates decision={decision} />
          <Group justify="flex-end">
            <Button
              variant="default"
              onClick={() => {
                setConfirmRemove(false);
              }}
            >
              Cancel
            </Button>
            <Button
              color="red"
              onClick={() => {
                setConfirmRemove(false);
                decide.mutate("remove");
              }}
            >
              Delete old files and import
            </Button>
          </Group>
        </Stack>
      </Modal>
    </Stack>
  );
}

/** The folder's files as they are now, collapsed by default (UI-REFRESH-9). */
function FolderItems({ decision }: { decision: ImportDecision }) {
  const items = decision.items ?? [];
  const [open, setOpen] = useState(false);
  const fold = useFold(items);
  if (items.length === 0) return null;
  return (
    <Stack gap={2}>
      <Group>
        <Button
          variant="subtle"
          size="compact-xs"
          aria-expanded={open}
          onClick={() => {
            setOpen((o) => !o);
          }}
        >
          {open
            ? "Hide the folder's files"
            : `Show the folder's ${String(items.length)} file${items.length === 1 ? "" : "s"}`}
        </Button>
      </Group>
      {open && (
        <>
          <Table fz="sm" withRowBorders={false} verticalSpacing={2} data-testid="import-items">
            <Table.Thead>
              <Table.Tr>
                <Table.Th>#</Table.Th>
                <Table.Th>Title</Table.Th>
                <Table.Th>Artist</Table.Th>
                <Table.Th>Album</Table.Th>
                <Table.Th>Length</Table.Th>
              </Table.Tr>
            </Table.Thead>
            <Table.Tbody>
              {fold.shown.map((item) => {
                const tags = item.tags ?? {};
                return (
                  <Table.Tr key={item.path}>
                    <Table.Td>{String(tags.track ?? "")}</Table.Td>
                    <Table.Td>{String(tags.title ?? basename(item.path))}</Table.Td>
                    <Table.Td>{String(tags.artist ?? "")}</Table.Td>
                    <Table.Td>{String(tags.album ?? "")}</Table.Td>
                    <Table.Td>{minutesSeconds(item.length)}</Table.Td>
                  </Table.Tr>
                );
              })}
            </Table.Tbody>
          </Table>
          {fold.control}
        </>
      )}
    </Stack>
  );
}

function Candidates({
  candidates,
  selected,
  onSelect,
  thresholds,
  lookupProblem,
}: {
  candidates: ImportCandidate[];
  selected: string | null;
  onSelect: (id: string) => void;
  thresholds: MatchThresholds | null;
  lookupProblem: string | null;
}) {
  const fold = useFold(candidates);
  if (candidates.length === 0 && lookupProblem) {
    // IMPORT-UI-20: say why there can't be candidates, not just that there are none
    return (
      <Alert color="yellow" data-testid="lookup-problem">
        <Text size="sm">{lookupProblem}</Text>
      </Alert>
    );
  }
  if (candidates.length === 0) {
    return (
      <Text size="sm" c="dimmed" data-testid="no-candidates">
        beets found no candidates. Search by ID or by artist and album, or import as-is.
      </Text>
    );
  }
  return (
    <Radio.Group value={selected} onChange={onSelect} label="Candidates (best match first)">
      <Stack gap={4} mt={4}>
        {fold.shown.map((c) => (
          <div key={c.id} data-testid="candidate" data-candidate={c.id}>
            <Radio
              value={c.id}
              size="xs"
              label={
                <Stack gap={0}>
                  <Group gap="xs" wrap="wrap">
                    <MatchBadge distance={c.distance} thresholds={thresholds} />
                    <Text size="sm" fw={500}>
                      {c.artist} - {c.album}
                    </Text>
                  </Group>
                  <Group gap="xs" wrap="wrap">
                    <Text size="xs" c="dimmed">
                      {[
                        c.source,
                        c.year,
                        c.country,
                        c.label,
                        c.catalognum,
                        c.media,
                        `${String(c.tracks)} tracks`,
                      ]
                        .filter((v) => v !== null && v !== undefined && v !== "")
                        .join(" · ")}
                    </Text>
                    {webUrl(c.url) && (
                      <Anchor
                        href={webUrl(c.url) ?? undefined}
                        target="_blank"
                        rel="noreferrer"
                        size="xs"
                      >
                        open on {c.source}
                      </Anchor>
                    )}
                  </Group>
                  <Penalties names={c.penalties ?? []} />
                </Stack>
              }
            />
          </div>
        ))}
        {fold.control}
      </Stack>
    </Radio.Group>
  );
}

const WARNING = { color: tc("warning") } as const;

/** beets' distance keys as words: `data_source` → "data source". */
function words(key: string): string {
  return key.replace(/_/g, " ");
}

/** Track penalties the table's columns already show; the rest are listed per row. */
const SHOWN_TRACK_PENALTIES = new Set([
  "track_title",
  "track_length",
  "track_index",
  "track_artist",
]);

/** Album fields beets compares, now and on the candidate (UI-REFRESH-18). */
function AlbumFields({ candidate }: { candidate: ImportCandidate }) {
  const fields = candidate.fields ?? [];
  if (fields.length === 0) return null;
  return (
    <Table fz="sm" withRowBorders={false} verticalSpacing={2} data-testid="album-fields">
      <Table.Thead>
        <Table.Tr>
          <Table.Th>Album field</Table.Th>
          <Table.Th>Now</Table.Th>
          <Table.Th>Candidate</Table.Th>
        </Table.Tr>
      </Table.Thead>
      <Table.Tbody>
        {fields.map((f) => (
          <Table.Tr
            key={f.field}
            data-testid="album-field"
            data-field={f.field}
            data-penalized={f.penalized ? "true" : undefined}
          >
            <Table.Td
              style={f.penalized ? WARNING : undefined}
              c={f.penalized ? undefined : "dimmed"}
            >
              {f.penalized ? "⚠ " : ""}
              {words(f.field)}
            </Table.Td>
            <Table.Td>
              <Diff old={f.current ?? ""} new={f.candidate ?? ""} side="old" empty="—" />
            </Table.Td>
            <Table.Td>
              <Diff old={f.current ?? ""} new={f.candidate ?? ""} side="new" empty="—" />
            </Table.Td>
          </Table.Tr>
        ))}
      </Table.Tbody>
    </Table>
  );
}

function TrackTable({
  candidate,
  thresholds,
}: {
  candidate: ImportCandidate;
  thresholds: MatchThresholds | null;
}) {
  const mapping = [...(candidate.mapping ?? [])].sort((a, b) => (a.track ?? 0) - (b.track ?? 0));
  const missing = candidate.missing ?? [];
  const unmatched = candidate.unmatched ?? [];
  // An artist column only when beets sees a track artist differ (various artists).
  const artists = mapping.some((m) => (m.penalties ?? []).includes("track_artist"));
  return (
    <Stack gap={4} data-testid="track-table">
      {/* The chosen candidate's match, above its comparison (UI-REFRESH-18). */}
      <Group gap="xs" wrap="wrap" data-testid="chosen-match">
        <MatchBadge distance={candidate.distance} thresholds={thresholds} />
        <Text size="sm" fw={500}>
          {candidate.artist} - {candidate.album}
        </Text>
      </Group>
      <AlbumFields candidate={candidate} />
      <Table fz="sm" withRowBorders={false} verticalSpacing={2}>
        <Table.Thead>
          <Table.Tr>
            <Table.Th>#</Table.Th>
            <Table.Th>Title now</Table.Th>
            <Table.Th>Candidate title</Table.Th>
            {artists && <Table.Th>Artist</Table.Th>}
            <Table.Th>Length</Table.Th>
          </Table.Tr>
        </Table.Thead>
        <Table.Tbody>
          {/* Every track, never folded: albums are rarely longer than the candidate list
              beside them (UI-REFRESH-12a). */}
          {mapping.map((m) => {
            const before = m.title_before ?? "";
            const after = m.title_after ?? "";
            const penalties = m.penalties ?? [];
            const has = (key: string) => penalties.includes(key);
            const other = penalties.filter((p) => !SHOWN_TRACK_PENALTIES.has(p));
            return (
              <Table.Tr
                key={m.item}
                data-testid="track"
                data-changed={before === after && penalties.length === 0 ? undefined : "true"}
                data-penalties={penalties.join(" ")}
              >
                <Table.Td>
                  {has("track_index") && m.track_before !== null && m.track_before !== undefined ? (
                    <Diff old={String(m.track_before)} new={String(m.track ?? "")} empty="" />
                  ) : (
                    <Text span fz="sm" c="dimmed">
                      {m.track ?? ""}
                    </Text>
                  )}
                </Table.Td>
                <Table.Td>
                  <Diff old={before} new={after} side="old" empty="" />
                </Table.Td>
                <Table.Td>
                  <Diff old={before} new={after} side="new" empty="" />
                  {other.length > 0 && (
                    <Text span fz="xs" style={WARNING} data-testid="track-penalties">
                      {" "}
                      ⚠ {other.map(words).join(", ")}
                    </Text>
                  )}
                </Table.Td>
                {artists && (
                  <Table.Td>
                    <Diff old={m.artist_before ?? ""} new={m.artist_after ?? ""} empty="" />
                  </Table.Td>
                )}
                <Table.Td data-testid="track-length">
                  {has("track_length") ? (
                    <Text span fz="sm" style={WARNING}>
                      ⚠ {minutesSeconds(m.length_before)} → {minutesSeconds(m.length)}
                    </Text>
                  ) : (
                    <Text span fz="sm" c="dimmed">
                      {minutesSeconds(m.length)}
                    </Text>
                  )}
                </Table.Td>
              </Table.Tr>
            );
          })}
        </Table.Tbody>
      </Table>
      {missing.length > 0 && (
        <Text size="sm" style={WARNING} data-testid="missing-tracks">
          ⚠ Missing tracks (no file): {missing.join(", ")}
        </Text>
      )}
      {unmatched.length > 0 && <UnmatchedFiles candidate={candidate} />}
    </Stack>
  );
}

function Search({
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

function Duplicates({ decision }: { decision: ImportDecision }) {
  const albums = decision.duplicates ?? [];
  return (
    <Stack gap={4} data-testid="duplicates">
      <Text size="sm" fw={500}>
        The library already has {albums.length === 1 ? "this album" : "these albums"}:
      </Text>
      {albums.map((a) => (
        <Text key={a.id} size="sm">
          {[a.fields.albumartist, a.fields.album].filter(Boolean).map(String).join(" - ") || a.id}
          {a.path && (
            <Text span size="xs" c="dimmed" ff="monospace">
              {" "}
              {a.path}
            </Text>
          )}
        </Text>
      ))}
    </Stack>
  );
}

/** IMPORT-EXTRAS-5: what happens to the files the selected release doesn't list. */
function UnmatchedFiles({ candidate }: { candidate: ImportCandidate }) {
  const extras = candidate.extras_as ?? [];
  if (extras.length === 0) {
    return (
      <Text size="sm" style={WARNING} data-testid="unmatched-files">
        ⚠ Unmatched files (no track): {(candidate.unmatched ?? []).map(basename).join(", ")}
      </Text>
    );
  }
  const first = extras[0]?.track ?? 0;
  const last = extras[extras.length - 1]?.track ?? first;
  const numbers =
    first === last ? `track ${String(first)}` : `tracks ${String(first)}–${String(last)}`;
  const files = extras.length === 1 ? "1 file isn't" : `${String(extras.length)} files aren't`;
  return (
    <Stack gap={0} data-testid="unmatched-files">
      <Text size="sm" style={WARNING}>
        ⚠ {files} on this release: imported as {numbers} with this release&apos;s album tags
      </Text>
      {extras.map((e) => (
        <Text key={e.item} size="xs" c="dimmed" ff="monospace">
          {e.disc ? `${String(e.disc)}-` : ""}
          {String(e.track)}. {basename(e.item)}
        </Text>
      ))}
    </Stack>
  );
}
