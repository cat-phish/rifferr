import {
  Alert,
  Badge,
  Button,
  Card,
  Checkbox,
  Group,
  Modal,
  NumberInput,
  SegmentedControl,
  SimpleGrid,
  Stack,
  Table,
  Text,
  TextInput,
  Title,
} from "@mantine/core";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Link, useNavigate } from "react-router";
import { api, ok } from "../api/client";
import type { components } from "../api/schema";
import { withProfile } from "../hooks/useProfile";
import { moveWithRules } from "../lib/format";
import type { Scope } from "../lib/grid";

type S = components["schemas"];
type ActionBody = S["LibraryActionRunBody"];
type ActionInput = Partial<ActionBody> & { kind: ActionBody["kind"] };
type DuplicateScope = "album" | "mb_albumid" | "item";

function toActionBody(input: ActionInput): ActionBody {
  return {
    query: "",
    // null: the server's default (200), or a custom command's own limit.
    limit: null,
    all: false,
    dry_run: false,
    no_move: true,
    apply_auto: false,
    confirm: false,
    ...input,
  };
}

const PLUGIN_CHECKS: {
  key: "missing" | "bad" | "check";
  plugin: string;
  label: string;
  description: string;
}[] = [
  {
    key: "missing",
    plugin: "missing",
    label: "Missing tracks (beet missing)",
    description: "Find incomplete albums compared to MusicBrainz",
  },
  {
    key: "bad",
    plugin: "badfiles",
    label: "Verify audio files (beet bad)",
    description: "Check audio files for corruption via the badfiles plugin",
  },
  {
    key: "check",
    plugin: "check",
    label: "Verify checksums (beet check)",
    description: "Verify stored file checksums via the check plugin",
  },
];

/** Library maintenance, health checks, and beets actions (LIBRARY-HUB-5 .. -12). */
export function LibraryActions({
  profile,
  onBrowse,
}: {
  profile: string;
  onBrowse: (query: string, scope?: Scope) => void;
}) {
  const navigate = useNavigate();
  const queryClient = useQueryClient();

  const stats = useQuery({
    queryKey: ["library-stats", profile, 0],
    retry: false,
    queryFn: async ({ signal }) =>
      ok(
        await api.GET("/api/profiles/{profile}/library/stats", {
          params: { path: { profile }, query: { recent_limit: 0 } },
          signal,
        }),
      ),
  });

  const config = useQuery({
    queryKey: ["library-config", profile],
    retry: false,
    queryFn: async ({ signal }) =>
      ok(
        await api.GET("/api/profiles/{profile}/library/config", {
          params: { path: { profile } },
          signal,
        }),
      ),
  });

  const scripts = useQuery({
    queryKey: ["scripts", profile],
    retry: false,
    queryFn: async ({ signal }) =>
      ok(
        await api.GET("/api/profiles/{profile}/scripts", {
          params: { path: { profile } },
          signal,
        }),
      ),
  });

  const workflows = useQuery({
    queryKey: ["workflows", profile],
    retry: false,
    queryFn: async ({ signal }) =>
      ok(
        await api.GET("/api/workflows", {
          params: { query: { profile } },
          signal,
        }),
      ),
  });

  // -- scan states ---------------------------------------------------------------------
  const [pruneQuery, setPruneQuery] = useState("");
  const pruneScan = useMutation({
    mutationFn: async () =>
      ok(
        await api.POST("/api/profiles/{profile}/library/prune-scan", {
          params: { path: { profile } },
          body: { query: pruneQuery },
        }),
      ),
  });

  const [dupScope, setDupScope] = useState<DuplicateScope>("album");
  const [dupQuery, setDupQuery] = useState("");
  const dupScan = useMutation({
    mutationFn: async () =>
      ok(
        await api.GET("/api/profiles/{profile}/library/duplicates", {
          params: { path: { profile }, query: { by: dupScope, query: dupQuery } },
        }),
      ),
  });

  const [driftQuery, setDriftQuery] = useState("");
  const driftScan = useMutation({
    mutationFn: async () =>
      ok(
        await api.GET("/api/profiles/{profile}/library/path-drift", {
          params: { path: { profile }, query: { query: driftQuery } },
        }),
      ),
  });

  // -- action states -------------------------------------------------------------------
  const [adoptPath, setAdoptPath] = useState("");
  const [syncQuery, setSyncQuery] = useState("");
  const [syncLimit, setSyncLimit] = useState<number>(200);
  const [updateNoMove, setUpdateNoMove] = useState(true);
  const [confirmModal, setConfirmModal] = useState<{
    title: string;
    detail: string;
    body: ActionInput;
  } | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [actionNotice, setActionNotice] = useState<string | null>(null);

  const runAction = useMutation({
    mutationFn: async (input: ActionInput) =>
      ok(
        await api.POST("/api/profiles/{profile}/library/actions/run", {
          params: { path: { profile } },
          body: toActionBody(input),
        }),
      ),
    onSuccess: async (created) => {
      setConfirmModal(null);
      setActionError(null);
      await navigate(withProfile(`/runs/${created.id}`, profile));
    },
    onError: (err) => {
      setActionError(err.message);
    },
  });

  const removeDup = useMutation({
    mutationFn: async (albumId: string) =>
      ok(
        await api.POST("/api/profiles/{profile}/library/remove", {
          params: { path: { profile } },
          body: { album_ids: [albumId], delete_files: false },
        }),
      ),
    onSuccess: () => {
      setActionNotice("Queued removal from library DB (files untouched).");
      dupScan.mutate();
    },
    onError: (err) => {
      setActionError(err.message);
    },
  });

  const trustCommands = useMutation({
    mutationFn: async (sha256: string) =>
      ok(
        await api.POST("/api/profiles/{profile}/library/commands/trust", {
          params: { path: { profile } },
          body: { sha256 },
        }),
      ),
    onSuccess: async () => {
      setActionError(null);
      await queryClient.invalidateQueries({ queryKey: ["library-config", profile] });
    },
    onError: (err) => {
      setActionError(err.message);
    },
  });

  const runScript = useMutation({
    mutationFn: async (name: string) =>
      ok(
        await api.POST("/api/profiles/{profile}/scripts/{name}/run-on-library", {
          params: { path: { profile, name } },
          body: { query: syncQuery, limit: syncLimit, all: false },
        }),
      ),
    onSuccess: async (created) => {
      await navigate(withProfile(`/runs/${created.id}`, profile));
    },
    onError: (err) => {
      setActionError(err.message);
    },
  });

  const plugins = new Set(stats.data?.plugins ?? []);
  const protectFields = config.data?.protect_fields ?? [];
  const customCommands = config.data?.library_commands ?? [];
  const enabledScripts = (scripts.data ?? []).filter((s) => s.run_on_library && s.valid);
  const pruneMissing = pruneScan.data?.missing ?? [];
  const prunePartial = pruneScan.data?.partial ?? [];
  const driftedAlbums = driftScan.data?.albums ?? [];
  // LIBRARY-HUB-24: ui.move_with's folder rules; with a problem, no check and no move.
  const moveWith = config.data?.move_with ?? null;
  const driftBlocked = !!moveWith?.problem;

  return (
    <Stack gap="md" data-testid="library-actions">
      {actionError && (
        <Alert
          color="red"
          withCloseButton
          onClose={() => {
            setActionError(null);
          }}
        >
          {actionError}
        </Alert>
      )}
      {actionNotice && (
        <Alert
          color="green"
          withCloseButton
          onClose={() => {
            setActionNotice(null);
          }}
        >
          {actionNotice}
        </Alert>
      )}

      <Title order={4}>Health &amp; inspection</Title>
      <SimpleGrid cols={{ base: 1, lg: 2 }} spacing="md">
        {/* Prune missing files */}
        <Card withBorder padding="md">
          <Stack gap="xs">
            <Title order={5}>Prune missing files</Title>
            <Text size="sm" c="dimmed">
              Scan for library entries whose audio files no longer exist on disk. Unreadable or
              unmounted paths are treated as present.
            </Text>
            <Group gap="xs" align="end">
              <TextInput
                style={{ flex: 1 }}
                size="xs"
                label="Query (optional)"
                placeholder="empty: all albums"
                value={pruneQuery}
                onChange={(e) => {
                  setPruneQuery(e.currentTarget.value);
                }}
              />
              <Button
                size="xs"
                variant="default"
                data-testid="prune-scan-btn"
                loading={pruneScan.isPending}
                onClick={() => {
                  pruneScan.mutate();
                }}
              >
                Scan
              </Button>
            </Group>
            {pruneScan.error && <Alert color="red">{pruneScan.error.message}</Alert>}
            {pruneScan.data && (
              <Stack gap="xs" data-testid="prune-scan-result">
                <Text size="sm">
                  Checked {pruneScan.data.checked} albums: <b>{pruneMissing.length}</b> completely
                  missing, <b>{prunePartial.length}</b> partially missing.
                </Text>
                {pruneMissing.length > 0 && (
                  <>
                    <Stack gap={2}>
                      {pruneMissing.slice(0, 8).map((a) => (
                        <Text key={a.id} size="xs" ff="monospace">
                          {a.label} ({a.item_count} tracks)
                        </Text>
                      ))}
                      {pruneMissing.length > 8 && (
                        <Text size="xs" c="dimmed">
                          …and {pruneMissing.length - 8} more
                        </Text>
                      )}
                    </Stack>
                    <Group gap="xs">
                      <Button
                        size="xs"
                        color="orange"
                        loading={runAction.isPending}
                        onClick={() => {
                          runAction.mutate({ kind: "prune", query: pruneQuery, apply_auto: false });
                        }}
                      >
                        Prune with review…
                      </Button>
                    </Group>
                  </>
                )}
              </Stack>
            )}
          </Stack>
        </Card>

        {/* Out-of-place paths */}
        <Card withBorder padding="md">
          <Stack gap="xs">
            <Title order={5}>Out-of-place paths</Title>
            <Text size="sm" c="dimmed" data-testid="drift-rules">
              {moveWith === null
                ? "Check which albums' current file paths differ from your beets path formats, then move them with journaled review."
                : `Compares each album's folder with the folder rules of ${moveWithRules(moveWith.value)}, then moves them with journaled review.`}
            </Text>
            {moveWith?.problem && (
              <Alert color="orange" p="xs" data-testid="drift-problem">
                {moveWith.problem}
              </Alert>
            )}
            <Group gap="xs" align="end">
              <TextInput
                style={{ flex: 1 }}
                size="xs"
                label="Query (optional)"
                placeholder="empty: all albums"
                value={driftQuery}
                onChange={(e) => {
                  setDriftQuery(e.currentTarget.value);
                }}
              />
              <Button
                size="xs"
                variant="default"
                data-testid="drift-scan-btn"
                disabled={driftBlocked}
                loading={driftScan.isPending}
                onClick={() => {
                  driftScan.mutate();
                }}
              >
                Check paths
              </Button>
            </Group>
            {driftScan.error && <Alert color="red">{driftScan.error.message}</Alert>}
            {driftScan.data && (
              <Stack gap="xs" data-testid="drift-scan-result">
                <Text size="sm">
                  Checked {driftScan.data.checked} albums: <b>{driftScan.data.drifted}</b> out of
                  place{driftScan.data.truncated ? " (showing first 200)" : ""}.
                </Text>
                {driftedAlbums.length > 0 && (
                  <>
                    <Stack gap={4}>
                      {driftedAlbums.slice(0, 6).map((a) => (
                        <Stack key={a.id} gap={0}>
                          <Text size="xs" fw={600}>
                            {a.label} ({a.drifted_files}/{a.item_count} files)
                          </Text>
                          <Text size="xs" c="dimmed" ff="monospace">
                            {a.current_dir} → {a.expected_dir}
                          </Text>
                        </Stack>
                      ))}
                    </Stack>
                    <Group gap="xs">
                      <Button
                        size="xs"
                        variant="light"
                        loading={runAction.isPending}
                        disabled={driftBlocked}
                        onClick={() => {
                          runAction.mutate({ kind: "move", query: driftQuery, limit: 200 });
                        }}
                      >
                        Move with review…
                      </Button>
                    </Group>
                  </>
                )}
                {(driftScan.data.outside ?? []).length > 0 && (
                  <Stack gap={4} data-testid="drift-outside">
                    <Text size="xs" fw={600}>
                      Outside the library folder or still in a run, never moved from here:
                    </Text>
                    {(driftScan.data.outside ?? []).slice(0, 6).map((a) => (
                      <Text key={a.id} size="xs" c="dimmed">
                        {a.label}: {a.current_dir}
                      </Text>
                    ))}
                  </Stack>
                )}
              </Stack>
            )}
          </Stack>
        </Card>
      </SimpleGrid>

      {/* Find duplicates */}
      <Card withBorder padding="md">
        <Stack gap="xs">
          <Title order={5}>Find duplicates</Title>
          <Text size="sm" c="dimmed">
            Scan the library database for duplicate albums or tracks without modifying anything.
          </Text>
          <Group gap="xs" align="end" wrap="wrap">
            <SegmentedControl
              size="xs"
              value={dupScope}
              onChange={(v) => {
                setDupScope(v === "mb_albumid" || v === "item" ? v : "album");
              }}
              data={[
                { value: "album", label: "Artist + Album" },
                { value: "mb_albumid", label: "MusicBrainz ID" },
                { value: "item", label: "Tracks" },
              ]}
            />
            <TextInput
              style={{ flex: 1, minWidth: 180 }}
              size="xs"
              placeholder="Optional beets query filter"
              value={dupQuery}
              onChange={(e) => {
                setDupQuery(e.currentTarget.value);
              }}
            />
            <Button
              size="xs"
              variant="default"
              data-testid="dup-scan-btn"
              loading={dupScan.isPending}
              onClick={() => {
                dupScan.mutate();
              }}
            >
              Scan duplicates
            </Button>
          </Group>
          {dupScan.error && <Alert color="red">{dupScan.error.message}</Alert>}
          {dupScan.data && (
            <Stack gap="xs" data-testid="dup-scan-result">
              <Text size="sm">
                Found <b>{dupScan.data.length}</b> duplicate group
                {dupScan.data.length === 1 ? "" : "s"}.
              </Text>
              {dupScan.data.length > 0 && (
                <Table.ScrollContainer minWidth={600}>
                  <Table striped withRowBorders>
                    <Table.Thead>
                      <Table.Tr>
                        <Table.Th>Group</Table.Th>
                        <Table.Th>Entry</Table.Th>
                        <Table.Th>Year</Table.Th>
                        <Table.Th>Format</Table.Th>
                        <Table.Th>Path</Table.Th>
                        <Table.Th />
                      </Table.Tr>
                    </Table.Thead>
                    <Table.Tbody>
                      {dupScan.data.slice(0, 40).flatMap((g) =>
                        g.entries.map((e, idx) => (
                          <Table.Tr key={`${g.key}:${e.id}`}>
                            <Table.Td>{idx === 0 ? g.key : ""}</Table.Td>
                            <Table.Td>{e.label}</Table.Td>
                            <Table.Td>{e.year ?? "—"}</Table.Td>
                            <Table.Td>
                              {e.format ?? "—"}
                              {e.bitrate ? ` (${String(Math.round(e.bitrate / 1000))} kbps)` : ""}
                            </Table.Td>
                            <Table.Td>
                              <Text size="xs" ff="monospace">
                                {e.path ?? "—"}
                              </Text>
                            </Table.Td>
                            <Table.Td>
                              {e.album_id && (
                                <Group gap={4} wrap="nowrap">
                                  <Button
                                    size="compact-xs"
                                    variant="default"
                                    onClick={() => {
                                      const m = /^album-(\d+)$/.exec(e.album_id);
                                      onBrowse(m?.[1] ? `id:${m[1]}` : "", "album");
                                    }}
                                  >
                                    Browse
                                  </Button>
                                  <Button
                                    size="compact-xs"
                                    variant="subtle"
                                    color="red"
                                    loading={removeDup.isPending}
                                    onClick={() => {
                                      removeDup.mutate(e.album_id);
                                    }}
                                  >
                                    Drop DB
                                  </Button>
                                </Group>
                              )}
                            </Table.Td>
                          </Table.Tr>
                        )),
                      )}
                    </Table.Tbody>
                  </Table>
                </Table.ScrollContainer>
              )}
            </Stack>
          )}
        </Stack>
      </Card>

      {/* Plugin checks */}
      <Card withBorder padding="md">
        <Stack gap="xs">
          <Title order={5}>Beets plugin checks</Title>
          <Text size="sm" c="dimmed">
            Read-only integrity checks powered by optional beets plugins enabled in this
            profile&apos;s beets config.
          </Text>
          <Group gap="xs" wrap="wrap">
            {PLUGIN_CHECKS.map((chk) => {
              const on = plugins.has(chk.plugin);
              return (
                <Button
                  key={chk.key}
                  size="xs"
                  variant={on ? "light" : "default"}
                  disabled={!on}
                  title={
                    on
                      ? chk.description
                      : `Enable the '${chk.plugin}' plugin in this profile's beets config`
                  }
                  onClick={() => {
                    runAction.mutate({
                      kind: "plugin_check",
                      plugin: chk.key,
                      query: syncQuery,
                      limit: syncLimit,
                    });
                  }}
                >
                  {chk.label}
                  {!on && (
                    <Badge size="xs" ml={6} color="gray" variant="light">
                      plugin off
                    </Badge>
                  )}
                </Button>
              );
            })}
          </Group>
        </Stack>
      </Card>

      <Title order={4}>Library operations &amp; backfills</Title>
      <SimpleGrid cols={{ base: 1, lg: 2 }} spacing="md">
        {/* Adopt existing folder */}
        <Card withBorder padding="md">
          <Stack gap="xs">
            <Title order={5}>Adopt existing music</Title>
            <Text size="sm" c="dimmed">
              Import albums already on disk into the beets database as-is (no autotagging, no tag
              writes, no file moves). Leave blank to scan the beets library directory.
            </Text>
            <Group gap="xs" align="end">
              <TextInput
                style={{ flex: 1 }}
                size="xs"
                label="Folder path (optional)"
                placeholder="default: beets directory"
                value={adoptPath}
                onChange={(e) => {
                  setAdoptPath(e.currentTarget.value);
                }}
              />
              <Button
                size="xs"
                variant="light"
                data-testid="adopt-btn"
                loading={runAction.isPending}
                onClick={() => {
                  runAction.mutate({
                    kind: "adopt",
                    path: adoptPath.trim() || null,
                  });
                }}
              >
                Adopt folder
              </Button>
            </Group>
          </Stack>
        </Card>

        {/* Backfills */}
        <Card withBorder padding="md">
          <Stack gap="xs">
            <Title order={5}>Backfills</Title>
            <Text size="sm" c="dimmed">
              Fill missing cover art (sent to review) or ReplayGain tags across matching albums.
            </Text>
            <Group gap="xs" wrap="wrap">
              <Button
                size="xs"
                variant="light"
                loading={runAction.isPending}
                onClick={() => {
                  runAction.mutate({
                    kind: "covers",
                    query: syncQuery || "^artpath::.",
                    limit: syncLimit,
                  });
                }}
              >
                Search missing covers (review)
              </Button>
              <Button
                size="xs"
                variant="default"
                disabled={!plugins.has("replaygain")}
                title={
                  plugins.has("replaygain")
                    ? "Run beet replaygain -a on albums without rg_album_gain"
                    : "Enable the 'replaygain' plugin in this profile's beets config"
                }
                onClick={() => {
                  setConfirmModal({
                    title: "Calculate ReplayGain",
                    detail: `Runs 'beet replaygain -a' on up to ${String(syncLimit)} albums matching ${syncQuery || "^rg_album_gain::."}.`,
                    body: {
                      kind: "replaygain",
                      query: syncQuery || "^rg_album_gain::.",
                      limit: syncLimit,
                      confirm: true,
                    },
                  });
                }}
              >
                Calculate missing ReplayGain
                {!plugins.has("replaygain") && (
                  <Badge size="xs" ml={6} color="gray" variant="light">
                    plugin off
                  </Badge>
                )}
              </Button>
            </Group>
          </Stack>
        </Card>
      </SimpleGrid>

      {/* Tag sync & metadata */}
      <Card withBorder padding="md">
        <Stack gap="sm">
          <Group justify="space-between" wrap="wrap">
            <Title order={5}>Tag sync &amp; metadata</Title>
            {protectFields.length > 0 && (
              <Badge color="blue" variant="light">
                Protected on mbsync: {protectFields.join(", ")}
              </Badge>
            )}
          </Group>
          <Group gap="xs" align="end" wrap="wrap">
            <TextInput
              style={{ flex: 1, minWidth: 200 }}
              size="xs"
              label="Beets query (shared scope for operations below)"
              placeholder="empty: all albums (up to limit)"
              value={syncQuery}
              onChange={(e) => {
                setSyncQuery(e.currentTarget.value);
              }}
            />
            <NumberInput
              size="xs"
              w={120}
              label="Limit"
              min={1}
              max={10000}
              value={syncLimit}
              onChange={(v) => {
                setSyncLimit(typeof v === "number" ? v : Number.parseInt(v, 10) || 200);
              }}
            />
          </Group>
          <Group gap="xs" wrap="wrap">
            <Button
              size="xs"
              variant="default"
              onClick={() => {
                runAction.mutate({
                  kind: "beet_write",
                  query: syncQuery,
                  limit: syncLimit,
                  dry_run: true,
                });
              }}
            >
              beet write (dry run)
            </Button>
            <Button
              size="xs"
              variant="light"
              onClick={() => {
                setConfirmModal({
                  title: "Write database tags to files",
                  detail: `Runs 'beet write' on up to ${String(syncLimit)} albums matching ${syncQuery || "(all albums)"}.`,
                  body: {
                    kind: "beet_write",
                    query: syncQuery,
                    limit: syncLimit,
                    dry_run: false,
                    confirm: true,
                  },
                });
              }}
            >
              beet write
            </Button>
            <Button
              size="xs"
              variant="default"
              onClick={() => {
                runAction.mutate({
                  kind: "beet_update",
                  query: syncQuery,
                  limit: syncLimit,
                  dry_run: true,
                  no_move: updateNoMove,
                });
              }}
            >
              beet update (dry run)
            </Button>
            <Button
              size="xs"
              variant="light"
              onClick={() => {
                setConfirmModal({
                  title: "Update library from tags on disk",
                  detail: `Runs 'beet update${updateNoMove ? " -M" : ""}' on up to ${String(syncLimit)} albums matching ${syncQuery || "(all albums)"}.`,
                  body: {
                    kind: "beet_update",
                    query: syncQuery,
                    limit: syncLimit,
                    dry_run: false,
                    no_move: updateNoMove,
                    confirm: true,
                  },
                });
              }}
            >
              beet update
            </Button>
            <Button
              size="xs"
              variant="light"
              onClick={() => {
                setConfirmModal({
                  title: "Sync metadata from MusicBrainz",
                  detail: `Runs 'beet mbsync' on up to ${String(syncLimit)} albums matching ${syncQuery || "(all albums)"}.${protectFields.length > 0 ? ` Protected fields (${protectFields.join(", ")}) will be restored afterwards.` : ""}`,
                  body: {
                    kind: "beet_mbsync",
                    query: syncQuery,
                    limit: syncLimit,
                    confirm: true,
                  },
                });
              }}
            >
              beet mbsync
            </Button>
          </Group>
          <Checkbox
            size="xs"
            label="Don't move files during beet update (-M)"
            checked={updateNoMove}
            onChange={(e) => {
              setUpdateNoMove(e.currentTarget.checked);
            }}
          />
        </Stack>
      </Card>

      {/* In-place workflows & enabled scripts */}
      <Card withBorder padding="md">
        <Stack gap="xs">
          <Title order={5}>In-place scripts &amp; workflows</Title>
          <Group gap="xs" wrap="wrap">
            {enabledScripts.map((s) => (
              <Button
                key={s.name}
                size="xs"
                variant="light"
                loading={runScript.isPending}
                onClick={() => {
                  runScript.mutate(s.name);
                }}
              >
                Run script: {s.name}
              </Button>
            ))}
            {(workflows.data ?? []).map((w) => (
              <Button
                key={w.name}
                component={Link}
                to={withProfile(`/workflows/${encodeURIComponent(w.name)}`, profile)}
                size="xs"
                variant="default"
              >
                Workflow: {w.name}
              </Button>
            ))}
            {enabledScripts.length === 0 && (workflows.data ?? []).length === 0 && (
              <Text size="sm" c="dimmed">
                No workflows or library-enabled scripts in this profile yet.
              </Text>
            )}
          </Group>
        </Stack>
      </Card>

      {/* Custom beet commands */}
      {customCommands.length > 0 && (
        <Card withBorder padding="md" data-testid="custom-commands-card">
          <Stack gap="xs">
            <Group justify="space-between">
              <Title order={5}>Custom beet commands</Title>
              <Badge color={config.data?.commands_trusted ? "green" : "orange"} variant="light">
                {config.data?.commands_trusted ? "Trusted" : "Needs trust"}
              </Badge>
            </Group>
            {!config.data?.commands_trusted && config.data?.commands_sha256 && (
              <Alert color="orange" title="Review custom commands before running">
                <Group justify="space-between" wrap="wrap" gap="xs">
                  <Text size="xs">
                    These commands come from <code>profile.yaml</code> (
                    <code>ui.library_commands</code>) and run as <code>beet</code> subprocesses.
                  </Text>
                  <Button
                    size="xs"
                    color="orange"
                    data-testid="trust-commands-btn"
                    loading={trustCommands.isPending}
                    onClick={() => {
                      trustCommands.mutate(config.data.commands_sha256);
                    }}
                  >
                    Trust commands
                  </Button>
                </Group>
              </Alert>
            )}
            <Stack gap="xs">
              {customCommands.map((cmd) => (
                <Group key={cmd.name} justify="space-between" wrap="wrap">
                  <Stack gap={0}>
                    <Group gap="xs">
                      <Text size="sm" fw={600}>
                        {cmd.name}
                      </Text>
                      <Text size="xs" ff="monospace" c="dimmed">
                        beet {cmd.command} {(cmd.args ?? []).join(" ")}
                      </Text>
                      {cmd.read_only && (
                        <Badge size="xs" variant="light">
                          read-only
                        </Badge>
                      )}
                    </Group>
                    {cmd.description && (
                      <Text size="xs" c="dimmed">
                        {cmd.description}
                      </Text>
                    )}
                  </Stack>
                  <Button
                    size="xs"
                    variant="light"
                    disabled={!config.data?.commands_trusted}
                    onClick={() => {
                      const body: ActionInput = {
                        kind: "custom_command",
                        command_name: cmd.name,
                        query: syncQuery || cmd.query || "",
                        limit: syncLimit || cmd.limit || 200,
                        confirm: true,
                      };
                      if (cmd.read_only) {
                        runAction.mutate(body);
                      } else {
                        setConfirmModal({
                          title: `Run ${cmd.name}`,
                          detail: `Runs 'beet ${cmd.command} ${(cmd.args ?? []).join(" ")}' on up to ${String(body.limit)} matching albums.`,
                          body,
                        });
                      }
                    }}
                  >
                    Run
                  </Button>
                </Group>
              ))}
            </Stack>
          </Stack>
        </Card>
      )}

      <Modal
        opened={confirmModal !== null}
        onClose={() => {
          setConfirmModal(null);
        }}
        title={confirmModal?.title ?? "Confirm action"}
      >
        {confirmModal && (
          <Stack gap="sm">
            <Text size="sm">{confirmModal.detail}</Text>
            <Group justify="flex-end">
              <Button
                variant="default"
                onClick={() => {
                  setConfirmModal(null);
                }}
              >
                Cancel
              </Button>
              <Button
                loading={runAction.isPending}
                onClick={() => {
                  runAction.mutate(confirmModal.body);
                }}
              >
                Start run
              </Button>
            </Group>
          </Stack>
        )}
      </Modal>
    </Stack>
  );
}
