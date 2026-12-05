import {
  ActionIcon,
  Alert,
  Button,
  Card,
  Code,
  Group,
  NumberInput,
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
import { ArtistNamesSection } from "../components/ArtistNamesSection";
import { ArtistVariantsSection } from "../components/ArtistVariantsSection";
import { useProfile } from "../hooks/useProfile";

type S = components["schemas"];
type Row = { value: string; label: string; count: number };

/** Rows shown at once in a remember editor; the filter narrows the rest. */
const SHOWN = 200;

/** The data files the profile's workflows use (F-CHOICE-MEMORY CHOICE-MEMORY-8b): remember
 * files with their editor, rules files (read-only for now, B-173) and the known artist
 * names (moved from Settings, CHOICE-MEMORY-8d). */
export function RulesPage() {
  const { profile } = useProfile();
  const files = useQuery({
    queryKey: ["rules", profile],
    enabled: profile !== null,
    queryFn: async () =>
      ok(
        await api.GET("/api/profiles/{profile}/rules", {
          params: { path: { profile: profile ?? "" } },
        }),
      ),
  });
  if (profile === null) return null;
  const list = files.data?.files ?? [];
  const names = files.data?.artist_names_used_by ?? [];
  return (
    <Stack>
      <Title order={2}>Rules</Title>
      <Text size="sm" c="dimmed">
        Files in this profile&rsquo;s <Code>rules/</Code> folder that its workflows use. Edits keep
        the files&rsquo; comments; changing them needs no new trust.
      </Text>
      {files.error && <Alert color="red">{files.error.message}</Alert>}
      {list
        .filter((f) => f.kind === "remember")
        .map((f) => (
          <Card withBorder key={f.file} data-testid="rules-remember" data-file={f.file}>
            <Stack gap="sm">
              <FileTitle file={f.file} what="Remembered choices" usedBy={f.used_by} />
              <RememberEditor profile={profile} file={f.file} />
            </Stack>
          </Card>
        ))}
      {list
        .filter((f) => f.kind === "rules")
        .map((f) => (
          <Card withBorder key={f.file} data-testid="rules-file" data-file={f.file}>
            <FileTitle file={f.file} what="Rules" usedBy={f.used_by} />
            <Text size="xs" c="dimmed">
              {f.exists ? "Edit it in the profile folder for now." : "The file doesn't exist yet."}
            </Text>
          </Card>
        ))}
      <Card withBorder data-testid="rules-artist-names">
        <Stack gap="sm">
          <FileTitle file={null} what="Known artist names" usedBy={names} />
          <ArtistNamesSection profile={profile} section="artist_names" />
        </Stack>
      </Card>
      <Card withBorder data-testid="rules-artist-variants">
        <Stack gap="sm">
          <FileTitle file={null} what="Artist variants" usedBy={[]} />
          <ArtistVariantsSection profile={profile} />
        </Stack>
      </Card>
    </Stack>
  );
}

function FileTitle({
  file,
  what,
  usedBy,
}: {
  file: string | null;
  what: string;
  usedBy: string[];
}) {
  return (
    <Stack gap={2}>
      <Group gap="xs">
        <Text fw={600}>{what}</Text>
        {file !== null && <Code>{file}</Code>}
      </Group>
      <Text size="xs" c="dimmed" data-testid="rules-used-by">
        {usedBy.length ? `Used by ${usedBy.join(", ")}` : "No workflow step uses it"}
      </Text>
    </Stack>
  );
}

function rows(remembered: Record<string, Record<string, number>>): Row[] {
  return Object.entries(remembered).flatMap(([value, counts]) =>
    Object.entries(counts).map(([label, count]) => ({ value, label, count })),
  );
}

/** CHOICE-MEMORY-8c: each value's labels and counts; change a label or count, or remove an
 * entry, then save the whole file. A file changed meanwhile is refused, never overwritten. */
function RememberEditor({ profile, file }: { profile: string; file: string }) {
  const queryClient = useQueryClient();
  const key = ["rules-remember", profile, file];
  const params = { params: { path: { profile }, query: { file } } };
  const loaded = useQuery({
    queryKey: key,
    queryFn: async () => ok(await api.GET("/api/profiles/{profile}/rules/remember", params)),
  });
  const [draft, setDraft] = useState<Row[] | null>(null);
  const [filter, setFilter] = useState("");
  const save = useMutation({
    mutationFn: async (next: Row[]) => {
      const remembered: Record<string, Record<string, number>> = {};
      for (const r of next) {
        const counts = (remembered[r.value] ??= {});
        counts[r.label] = (counts[r.label] ?? 0) + r.count;
      }
      return ok(
        await api.PUT("/api/profiles/{profile}/rules/remember", {
          ...params,
          body: { sha256: loaded.data?.sha256 ?? null, remembered },
        }),
      );
    },
    onSuccess: (data: S["RememberOut"]) => {
      queryClient.setQueryData(key, data);
      setDraft(null);
    },
  });
  const data = loaded.data;
  const current = draft ?? (data ? rows(data.remembered) : []);
  const wanted = filter.trim().toLowerCase();
  const shown = current
    .map((r, i) => ({ r, i }))
    .filter(
      ({ r }) => r.value.toLowerCase().includes(wanted) || r.label.toLowerCase().includes(wanted),
    );
  const edit = (i: number, change: Partial<Row> | null) => {
    setDraft(
      change === null
        ? current.filter((_, j) => j !== i)
        : current.map((r, j) => (j === i ? { ...r, ...change } : r)),
    );
  };
  return (
    <Stack gap="xs" data-testid="remember-editor">
      {loaded.error && <Alert color="red">{loaded.error.message}</Alert>}
      {save.error && (
        <Alert color="red" data-testid="remember-error">
          {save.error.message}{" "}
          <Button
            size="compact-xs"
            variant="light"
            onClick={() => {
              setDraft(null);
              save.reset();
              void loaded.refetch();
            }}
          >
            Reload
          </Button>
        </Alert>
      )}
      {data && current.length === 0 && (
        <Text size="sm" c="dimmed">
          Nothing remembered yet. Choices are counted here as albums are decided.
        </Text>
      )}
      {current.length > 0 && (
        <TextInput
          size="xs"
          label="Filter"
          value={filter}
          onChange={(e) => {
            setFilter(e.currentTarget.value);
          }}
        />
      )}
      {shown.length > 0 && (
        <Table withRowBorders verticalSpacing={2} data-testid="remember-rows">
          <Table.Tbody>
            {shown.slice(0, SHOWN).map(({ r, i }) => (
              <Table.Tr key={i} data-testid="remember-row">
                <Table.Td>
                  <Text size="sm">{r.value}</Text>
                </Table.Td>
                <Table.Td>
                  <TextInput
                    size="xs"
                    aria-label={`Label for ${r.value}`}
                    value={r.label}
                    onChange={(e) => {
                      edit(i, { label: e.currentTarget.value });
                    }}
                  />
                </Table.Td>
                <Table.Td w={90}>
                  <NumberInput
                    size="xs"
                    min={1}
                    aria-label={`Count of ${r.label} for ${r.value}`}
                    value={r.count}
                    onChange={(v) => {
                      edit(i, { count: typeof v === "number" ? v : Number(v) || 0 });
                    }}
                  />
                </Table.Td>
                <Table.Td w={40}>
                  <ActionIcon
                    variant="subtle"
                    color="red"
                    aria-label={`Remove ${r.label} for ${r.value}`}
                    onClick={() => {
                      edit(i, null);
                    }}
                  >
                    ✕
                  </ActionIcon>
                </Table.Td>
              </Table.Tr>
            ))}
          </Table.Tbody>
        </Table>
      )}
      {shown.length > SHOWN && (
        <Text size="xs" c="dimmed">
          {String(shown.length - SHOWN)} more; filter to find them.
        </Text>
      )}
      {draft !== null && (
        <Group gap="xs" justify="flex-end">
          <Button
            size="xs"
            variant="default"
            onClick={() => {
              setDraft(null);
            }}
          >
            Discard
          </Button>
          <Button
            size="xs"
            loading={save.isPending}
            onClick={() => {
              save.mutate(draft);
            }}
          >
            Save
          </Button>
        </Group>
      )}
    </Stack>
  );
}
