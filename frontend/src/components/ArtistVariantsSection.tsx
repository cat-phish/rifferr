import { ActionIcon, Alert, Code, Stack, Table, Text } from "@mantine/core";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, ok } from "../api/client";

/** F-ARTIST-VARIANTS ARTIST-VARIANTS-15: remembered "different artists" pairs and chosen
 * spellings, with a remove button each. Removing one changes no album; later runs ask
 * again (a pair) or stop preselecting (a spelling). */
export function ArtistVariantsSection({ profile }: { profile: string }) {
  const queryClient = useQueryClient();
  const key = ["artist-variants", profile];
  const path = { params: { path: { profile } } };
  const memory = useQuery({
    queryKey: key,
    retry: false,
    queryFn: async () => ok(await api.GET("/api/profiles/{profile}/artist-variants/memory", path)),
  });
  const forget = useMutation({
    mutationFn: async (body: { different: string[] } | { preferred: string }) =>
      ok(await api.DELETE("/api/profiles/{profile}/artist-variants/memory", { ...path, body })),
    onSuccess: (data) => {
      queryClient.setQueryData(key, data);
    },
  });
  const data = memory.data;
  const pairs = data?.different ?? [];
  const preferred = Object.entries(data?.preferred ?? {});
  return (
    <Stack gap="sm" data-testid="artist-variants">
      <Text size="sm" c="dimmed">
        Decisions on artist-variant cards: names that are different artists, and the spelling chosen
        for a name. Removing one changes no album.
      </Text>
      {memory.error && <Alert color="red">{memory.error.message}</Alert>}
      {data && data.file === null && (
        <Alert color="yellow">
          Nothing is remembered: set <Code>memory:</Code> in the{" "}
          <Code>rifferr.artist_variants</Code> rules file of the profile&rsquo;s beets config.
        </Alert>
      )}
      {data?.file && (
        <Text size="xs" c="dimmed">
          File: <Code>{data.file}</Code>
        </Text>
      )}
      {forget.error && <Alert color="red">{forget.error.message}</Alert>}
      {data?.file && pairs.length === 0 && preferred.length === 0 && (
        <Text size="sm" c="dimmed">
          Nothing remembered yet.
        </Text>
      )}
      {(pairs.length > 0 || preferred.length > 0) && (
        <Table withRowBorders verticalSpacing={2} data-testid="artist-variants-list">
          <Table.Tbody>
            {pairs.map((p) => (
              <Table.Tr key={`d:${p.join("\u0000")}`}>
                <Table.Td>
                  <Text size="sm">
                    {p.join(" / ")}{" "}
                    <Text span size="xs" c="dimmed">
                      different artists
                    </Text>
                  </Text>
                </Table.Td>
                <Table.Td w={40}>
                  <ActionIcon
                    variant="subtle"
                    color="red"
                    aria-label={`Forget ${p.join(" / ")}`}
                    disabled={forget.isPending}
                    onClick={() => {
                      forget.mutate({ different: p });
                    }}
                  >
                    ✕
                  </ActionIcon>
                </Table.Td>
              </Table.Tr>
            ))}
            {preferred.map(([k, spelling]) => (
              <Table.Tr key={`p:${k}`}>
                <Table.Td>
                  <Text size="sm">
                    {spelling}{" "}
                    <Text span size="xs" c="dimmed">
                      chosen spelling
                    </Text>
                  </Text>
                </Table.Td>
                <Table.Td w={40}>
                  <ActionIcon
                    variant="subtle"
                    color="red"
                    aria-label={`Forget ${spelling}`}
                    disabled={forget.isPending}
                    onClick={() => {
                      forget.mutate({ preferred: k });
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
