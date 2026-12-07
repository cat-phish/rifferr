import {
  ActionIcon,
  Alert,
  Badge,
  Button,
  Card,
  Group,
  Modal,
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
import { api, ok } from "../api/client";
import type { components } from "../api/schema";
import { CoverPicker } from "./CoverPicker";
import type { Scope } from "../lib/grid";

type S = components["schemas"];
type SavedQuery = S["SavedQuery"];
type RecentAlbum = S["RecentAlbum"];

function formatTotalRuntime(seconds: number): string {
  const total = Math.max(0, Math.round(seconds));
  const days = Math.floor(total / 86400);
  const hours = Math.floor((total % 86400) / 3600);
  const mins = Math.floor((total % 3600) / 60);
  if (days > 0) return `${String(days)}d ${String(hours)}h`;
  if (hours > 0) return `${String(hours)}h ${String(mins)}m`;
  return `${String(mins)}m`;
}

function albumBrowseQuery(a: RecentAlbum): string {
  const match = /^album-(\d+)$/.exec(a.id);
  if (match?.[1]) return `id:${match[1]}`;
  if (a.album) return `'album:${a.album.replaceAll("'", "\\'")}'`;
  return "";
}

/** Default landing view of `/library` (LIBRARY-HUB-4, -11, -12): instant SQL stats,
 * attention chips, saved queries, and recently added albums. */
export function LibraryOverview({
  profile,
  onBrowse,
  onOpenActions,
}: {
  profile: string;
  onBrowse: (query: string, scope?: Scope) => void;
  onOpenActions: () => void;
}) {
  const queryClient = useQueryClient();
  const [saveOpen, setSaveOpen] = useState(false);
  const [coverAlbum, setCoverAlbum] = useState<RecentAlbum | null>(null);

  const stats = useQuery({
    queryKey: ["library-stats", profile, 15],
    retry: false,
    queryFn: async ({ signal }) =>
      ok(
        await api.GET("/api/profiles/{profile}/library/stats", {
          params: { path: { profile }, query: { recent_limit: 15 } },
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

  const saveQueries = useMutation({
    mutationFn: async (next: SavedQuery[]) =>
      ok(
        await api.PUT("/api/profiles/{profile}/library/saved-queries", {
          params: { path: { profile } },
          body: { saved_queries: next },
        }),
      ),
    onSuccess: async () => {
      await queryClient.invalidateQueries({ queryKey: ["library-config", profile] });
    },
  });

  const saved = config.data?.saved_queries ?? [];
  const data = stats.data;
  const formats = data?.formats ?? [];
  const recent = data?.recent ?? [];
  const missingArt = data?.attention?.missing_art ?? 0;
  const missingYear = data?.attention?.missing_year ?? 0;
  const missingGenre = data?.attention?.missing_genre ?? 0;

  return (
    <Stack gap="md" data-testid="library-overview">
      {stats.error && (
        <Alert color="red" data-testid="overview-error">
          {stats.error.message}
        </Alert>
      )}
      {data && !data.db_initialized && (
        <Alert color="blue" title="Library not initialized yet" data-testid="db-uninitialized">
          <Group justify="space-between" align="center" wrap="wrap" gap="sm">
            <Text size="sm">
              This profile&apos;s beets database has not been created yet. Import an album or adopt
              an existing folder to populate it.
            </Text>
            <Button size="xs" variant="light" onClick={onOpenActions}>
              Open Actions
            </Button>
          </Group>
        </Alert>
      )}

      <SimpleGrid cols={{ base: 2, sm: 4 }} spacing="sm">
        <StatCard label="Albums" value={data ? data.albums.toLocaleString() : "…"} />
        <StatCard label="Tracks" value={data ? data.items.toLocaleString() : "…"} />
        <StatCard label="Album artists" value={data ? data.artists.toLocaleString() : "…"} />
        <StatCard
          label="Total runtime"
          value={data ? formatTotalRuntime(data.total_length) : "…"}
        />
      </SimpleGrid>

      {data && formats.length > 0 && (
        <Card withBorder padding="sm">
          <Stack gap="xs">
            <Text size="sm" fw={600}>
              Formats
            </Text>
            <Group gap="xs" wrap="wrap">
              {formats.map((f) => (
                <Button
                  key={f.format}
                  size="compact-xs"
                  variant="light"
                  onClick={() => {
                    onBrowse(`format:${f.format}`, "item");
                  }}
                >
                  {f.format}: {f.albums.toLocaleString()} album{f.albums === 1 ? "" : "s"} (
                  {f.items.toLocaleString()} tracks)
                </Button>
              ))}
            </Group>
          </Stack>
        </Card>
      )}

      {data && (
        <Card withBorder padding="sm">
          <Stack gap="xs">
            <Group justify="space-between">
              <Text size="sm" fw={600}>
                Quick filters
              </Text>
              <Button
                size="compact-xs"
                variant="subtle"
                onClick={() => {
                  onBrowse("", "album");
                }}
              >
                Browse all albums →
              </Button>
            </Group>
            <Group gap="xs" wrap="wrap">
              <Button
                size="compact-sm"
                variant="default"
                data-testid="filter-missing-art"
                onClick={() => {
                  onBrowse("^artpath::.", "album");
                }}
                rightSection={
                  <Badge size="xs" color={missingArt > 0 ? "orange" : "gray"} variant="light">
                    {missingArt}
                  </Badge>
                }
              >
                Missing cover art
              </Button>
              <Button
                size="compact-sm"
                variant="default"
                data-testid="filter-missing-year"
                onClick={() => {
                  onBrowse("year:0", "album");
                }}
                rightSection={
                  <Badge size="xs" color={missingYear > 0 ? "orange" : "gray"} variant="light">
                    {missingYear}
                  </Badge>
                }
              >
                Missing year
              </Button>
              <Button
                size="compact-sm"
                variant="default"
                data-testid="filter-missing-genre"
                onClick={() => {
                  onBrowse("^genres::.", "album");
                }}
                rightSection={
                  <Badge size="xs" color={missingGenre > 0 ? "orange" : "gray"} variant="light">
                    {missingGenre}
                  </Badge>
                }
              >
                Missing genre
              </Button>
            </Group>
          </Stack>
        </Card>
      )}

      <Card withBorder padding="sm">
        <Stack gap="xs">
          <Group justify="space-between">
            <Text size="sm" fw={600}>
              Saved queries
            </Text>
            <Button
              size="compact-xs"
              variant="light"
              data-testid="add-saved-query"
              onClick={() => {
                setSaveOpen(true);
              }}
            >
              + Save query
            </Button>
          </Group>
          {saveQueries.error && <Alert color="red">{saveQueries.error.message}</Alert>}
          {saved.length === 0 ? (
            <Text size="sm" c="dimmed">
              No saved queries yet. Save common beets filters for one-click browsing.
            </Text>
          ) : (
            <Group gap="xs" wrap="wrap">
              {saved.map((q) => (
                <Group key={q.name} gap={2} wrap="nowrap">
                  <Button
                    size="compact-sm"
                    variant="light"
                    data-testid={`saved-query-${q.name}`}
                    onClick={() => {
                      onBrowse(q.query, q.scope === "item" ? "item" : "album");
                    }}
                    title={q.description ?? q.query}
                  >
                    {q.name}
                    {q.scope === "item" && (
                      <Badge size="xs" ml={6} variant="outline">
                        items
                      </Badge>
                    )}
                  </Button>
                  <ActionIcon
                    size="sm"
                    variant="subtle"
                    color="gray"
                    aria-label={`Delete saved query ${q.name}`}
                    onClick={() => {
                      saveQueries.mutate(saved.filter((s) => s.name !== q.name));
                    }}
                  >
                    ×
                  </ActionIcon>
                </Group>
              ))}
            </Group>
          )}
        </Stack>
      </Card>

      <Card withBorder padding="sm">
        <Stack gap="xs">
          <Title order={4}>Recently added</Title>
          {!data || recent.length === 0 ? (
            <Text size="sm" c="dimmed">
              {stats.isLoading ? "Loading…" : "No albums in this library yet."}
            </Text>
          ) : (
            <Table.ScrollContainer minWidth={540}>
              <Table striped highlightOnHover withRowBorders>
                <Table.Thead>
                  <Table.Tr>
                    <Table.Th>Album artist</Table.Th>
                    <Table.Th>Album</Table.Th>
                    <Table.Th>Year</Table.Th>
                    <Table.Th>Format</Table.Th>
                    <Table.Th>Tracks</Table.Th>
                    <Table.Th>Art</Table.Th>
                    <Table.Th />
                  </Table.Tr>
                </Table.Thead>
                <Table.Tbody>
                  {recent.map((a) => (
                    <Table.Tr key={a.id} data-testid="recent-album-row">
                      <Table.Td>{a.albumartist || "—"}</Table.Td>
                      <Table.Td>{a.album || a.id}</Table.Td>
                      <Table.Td>{a.year ?? "—"}</Table.Td>
                      <Table.Td>{a.format ?? "—"}</Table.Td>
                      <Table.Td>{a.item_count}</Table.Td>
                      <Table.Td>
                        <Badge size="xs" color={a.has_art ? "green" : "gray"} variant="light">
                          {a.has_art ? "Yes" : "None"}
                        </Badge>
                      </Table.Td>
                      <Table.Td>
                        <Group gap={4} justify="flex-end" wrap="nowrap">
                          <Button
                            size="compact-xs"
                            variant="default"
                            onClick={() => {
                              onBrowse(albumBrowseQuery(a), "album");
                            }}
                          >
                            Edit
                          </Button>
                          <Button
                            size="compact-xs"
                            variant="subtle"
                            onClick={() => {
                              setCoverAlbum(a);
                            }}
                          >
                            Cover
                          </Button>
                        </Group>
                      </Table.Td>
                    </Table.Tr>
                  ))}
                </Table.Tbody>
              </Table>
            </Table.ScrollContainer>
          )}
        </Stack>
      </Card>

      <SaveQueryModal
        opened={saveOpen}
        existing={saved}
        saving={saveQueries.isPending}
        onClose={() => {
          setSaveOpen(false);
        }}
        onSave={(entry) => {
          saveQueries.mutate([...saved.filter((s) => s.name !== entry.name), entry], {
            onSuccess: () => {
              setSaveOpen(false);
            },
          });
        }}
      />

      <Modal
        opened={coverAlbum !== null}
        onClose={() => {
          setCoverAlbum(null);
        }}
        title="Change cover"
        size="90%"
      >
        {coverAlbum !== null && (
          <CoverPicker
            profile={profile}
            mode={{
              kind: "album",
              albumId: coverAlbum.id,
              label: coverAlbum.albumartist
                ? `${coverAlbum.albumartist} - ${coverAlbum.album}`
                : coverAlbum.album || coverAlbum.id,
            }}
          />
        )}
      </Modal>
    </Stack>
  );
}

function StatCard({ label, value }: { label: string; value: string }) {
  return (
    <Card withBorder padding="sm">
      <Text size="xs" c="dimmed">
        {label}
      </Text>
      <Text size="xl" fw={700}>
        {value}
      </Text>
    </Card>
  );
}

export function SaveQueryModal({
  opened,
  initialQuery = "",
  initialScope = "album",
  existing,
  saving,
  onClose,
  onSave,
}: {
  opened: boolean;
  initialQuery?: string;
  initialScope?: Scope;
  existing: SavedQuery[];
  saving: boolean;
  onClose: () => void;
  onSave: (entry: SavedQuery) => void;
}) {
  const [name, setName] = useState("");
  const [query, setQuery] = useState(initialQuery);
  const [scope, setScope] = useState<Scope>(initialScope);
  const [description, setDescription] = useState("");

  const trimmed = name.trim();
  const duplicate = existing.some((q) => q.name === trimmed);

  return (
    <Modal opened={opened} onClose={onClose} title="Save library query">
      <Stack gap="sm">
        <TextInput
          label="Name"
          placeholder="Missing cover art"
          value={name}
          onChange={(e) => {
            setName(e.currentTarget.value);
          }}
          description={
            duplicate ? "Will replace the existing saved query with this name" : undefined
          }
        />
        <TextInput
          label="Beets query"
          placeholder="^artpath::."
          value={query}
          onChange={(e) => {
            setQuery(e.currentTarget.value);
          }}
        />
        <SegmentedControl
          aria-label="Saved query scope"
          value={scope}
          onChange={(v) => {
            setScope(v === "item" ? "item" : "album");
          }}
          data={[
            { value: "album", label: "Albums" },
            { value: "item", label: "Items" },
          ]}
        />
        <TextInput
          label="Description (optional)"
          value={description}
          onChange={(e) => {
            setDescription(e.currentTarget.value);
          }}
        />
        <Group justify="flex-end">
          <Button variant="default" onClick={onClose}>
            Cancel
          </Button>
          <Button
            disabled={!trimmed}
            loading={saving}
            onClick={() => {
              onSave({
                name: trimmed,
                query,
                scope,
                description: description.trim() || null,
              });
              setName("");
              setDescription("");
            }}
          >
            Save
          </Button>
        </Group>
      </Stack>
    </Modal>
  );
}
