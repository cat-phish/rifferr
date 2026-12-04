import {
  ActionIcon,
  Alert,
  Button,
  Code,
  Group,
  Stack,
  Table,
  Text,
  TextInput,
} from "@mantine/core";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { api, ok } from "../api/client";

/** C-ALBUM-FACTS ALBUM-FACTS-7a: names known to be one artist, as "One artist" remembers
 * them; add and remove here. Removing one changes no album; later runs ask again. */
export function ArtistNamesSection({ profile }: { profile: string; section: string }) {
  const queryClient = useQueryClient();
  const key = ["artist-names", profile];
  const path = { params: { path: { profile } } };
  const names = useQuery({
    queryKey: key,
    retry: false,
    queryFn: async () => ok(await api.GET("/api/profiles/{profile}/artist-names", path)),
  });
  const [draft, setDraft] = useState("");
  const [filter, setFilter] = useState("");
  const change = useMutation({
    mutationFn: async ({ op, name }: { op: "add" | "remove"; name: string }) =>
      op === "add"
        ? ok(await api.POST("/api/profiles/{profile}/artist-names", { ...path, body: { name } }))
        : ok(await api.DELETE("/api/profiles/{profile}/artist-names", { ...path, body: { name } })),
    onSuccess: (data, { op }) => {
      queryClient.setQueryData(key, data);
      if (op === "add") setDraft("");
    },
  });
  const data = names.data;
  const shown = (data?.names ?? []).filter((n) =>
    n.toLowerCase().includes(filter.trim().toLowerCase()),
  );
  return (
    <Stack gap="sm" data-testid="artist-names">
      <Text size="sm" c="dimmed">
        Album artists known to be one artist although they contain a joiner (&ldquo;AC/DC&rdquo;).
        Choosing <b>One artist</b> on a card adds the name; removing one here changes no album, and
        later runs ask about it again.
      </Text>
      {names.error && <Alert color="red">{names.error.message}</Alert>}
      {data && data.file === null && (
        <Alert color="yellow">
          No names file is set. Add{" "}
          <Code>
            rifferr: {"{"}artist_names: artist-names.yaml{"}"}
          </Code>{" "}
          to the profile&rsquo;s beets config.
        </Alert>
      )}
      {data?.file && (
        <Text size="xs" c="dimmed">
          File: <Code>{data.file}</Code>
        </Text>
      )}
      {change.error && <Alert color="red">{change.error.message}</Alert>}
      {data?.file && (
        <Group align="end">
          <TextInput
            label="Add a name"
            value={draft}
            onChange={(e) => {
              setDraft(e.currentTarget.value);
            }}
          />
          <Button
            disabled={draft.trim() === "" || change.isPending}
            onClick={() => {
              change.mutate({ op: "add", name: draft.trim() });
            }}
          >
            Add
          </Button>
          <TextInput
            label="Filter"
            value={filter}
            onChange={(e) => {
              setFilter(e.currentTarget.value);
            }}
          />
        </Group>
      )}
      {data && data.names.length === 0 && data.file && (
        <Text size="sm" c="dimmed">
          No names yet.
        </Text>
      )}
      {shown.length > 0 && (
        <Table withRowBorders verticalSpacing={2} data-testid="artist-names-list">
          <Table.Tbody>
            {shown.map((n) => (
              <Table.Tr key={n}>
                <Table.Td>
                  <Text size="sm">{n}</Text>
                </Table.Td>
                <Table.Td w={40}>
                  <ActionIcon
                    variant="subtle"
                    color="red"
                    aria-label={`Remove ${n}`}
                    disabled={change.isPending}
                    onClick={() => {
                      change.mutate({ op: "remove", name: n });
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
    </Stack>
  );
}
