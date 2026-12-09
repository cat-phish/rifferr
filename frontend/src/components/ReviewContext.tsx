import { Anchor, Group, Stack, Table, Text } from "@mantine/core";
import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { api, ok } from "../api/client";
import type { components } from "../api/schema";
import { trackDuration } from "../lib/format";
import { display, type FieldKinds, type FieldValue } from "../lib/grid";

type ActionWhy = components["schemas"]["ActionWhy"];
type Kinds = FieldKinds | null | undefined;

const value = (v: unknown, kind?: "duration") =>
  v === null || v === undefined ? "(missing)" : display(v as FieldValue, kind) || '""';

/** REVIEW-CONTEXT-4: each action's conditions, as written, with the album's values. */
export function WhyLines({ why, kinds }: { why: readonly ActionWhy[]; kinds: Kinds }) {
  if (why.length === 0) return null;
  return (
    <Stack gap={2} data-testid="review-why">
      {why.map((w) => (
        <Text size="sm" key={w.action}>
          <Text span size="sm" c="dimmed">
            Why{" "}
          </Text>
          <Text span size="sm" fw={500}>
            {w.action}:
          </Text>{" "}
          {(w.terms ?? []).map((t, i) => (
            <Text span size="sm" key={t.term} c={t.matched ? undefined : "dimmed"}>
              {i > 0 && " · "}
              <Text span size="sm" ff="monospace">
                {t.term}
              </Text>
              {(t.fields ?? []).length > 0 && " → "}
              {(t.fields ?? []).map((f) => value(t.values?.[f], kinds?.[f])).join(", ")}
            </Text>
          ))}
        </Text>
      ))}
    </Stack>
  );
}

/** REVIEW-CONTEXT-6: the step's `show` fields, as the album holds them now. */
export function AlbumLine({
  shown,
  kinds,
}: {
  shown: Record<string, unknown> | null | undefined;
  kinds: Kinds;
}) {
  const entries = Object.entries(shown ?? {});
  if (entries.length === 0) return null;
  return (
    <Text size="sm" data-testid="review-album-line">
      <Text span size="sm" c="dimmed">
        Album{" "}
      </Text>
      {entries.map(([f, v], i) => (
        <Text span size="sm" key={f}>
          {i > 0 && " · "}
          <Text span size="sm" c="dimmed" ff="monospace">
            {f}
          </Text>{" "}
          {value(v, kinds?.[f])}
        </Text>
      ))}
    </Text>
  );
}

/** REVIEW-CONTEXT-7, -8: the album's tracks, fetched only when opened. */
export function TracksSection({ changesetId, kinds }: { changesetId: string; kinds: Kinds }) {
  const [open, setOpen] = useState(false);
  const tracks = useQuery({
    queryKey: ["changeset-tracks", changesetId],
    enabled: open,
    retry: false,
    queryFn: async () =>
      ok(
        await api.GET("/api/changesets/{changeset_id}/tracks", {
          params: { path: { changeset_id: changesetId } },
        }),
      ),
  });
  const data = tracks.data;
  const items = data?.items ?? [];
  const multiDisc = new Set(items.map((t) => t.disc ?? 1)).size > 1;
  const extra = [...new Set(items.flatMap((t) => Object.keys(t.fields ?? {})))];
  const summary =
    data && !data.missing ? ` (${String(items.length)}, ${trackDuration(data.total_length)})` : "";
  return (
    <Stack gap={4} data-testid="review-tracks">
      <Group gap="xs">
        <Anchor
          component="button"
          type="button"
          size="sm"
          onClick={() => {
            setOpen(!open);
          }}
        >
          {open ? "▾" : "▸"} Tracks{summary}
        </Anchor>
      </Group>
      {open && tracks.isLoading && (
        <Text size="xs" c="dimmed">
          Loading tracks…
        </Text>
      )}
      {open && tracks.error && (
        <Text size="xs" c="dimmed">
          Tracks unavailable: {tracks.error.message}
        </Text>
      )}
      {open && data?.missing && (
        <Text size="sm" c="dimmed" data-testid="review-album-gone">
          Album no longer in the library
        </Text>
      )}
      {open && data && !data.missing && (
        <Table withRowBorders={false} verticalSpacing={0} data-testid="review-track-list">
          <Table.Tbody>
            {items.map((t) => (
              <Table.Tr key={t.id}>
                <Table.Td>
                  <Text size="sm" c="dimmed">
                    {multiDisc ? `${String(t.disc ?? "")}-` : ""}
                    {t.track ?? ""}
                  </Text>
                </Table.Td>
                <Table.Td>
                  <Text size="sm">{t.title ?? ""}</Text>
                </Table.Td>
                <Table.Td>
                  <Text size="sm" c="dimmed">
                    {t.length === null || t.length === undefined ? "" : trackDuration(t.length)}
                  </Text>
                </Table.Td>
                {extra.map((f) => (
                  <Table.Td key={f}>
                    <Text size="sm">{display(t.fields?.[f] ?? null, kinds?.[f])}</Text>
                  </Table.Td>
                ))}
              </Table.Tr>
            ))}
          </Table.Tbody>
        </Table>
      )}
      {open && data?.truncated && (
        <Text size="xs" c="dimmed">
          Only the first {items.length} tracks are listed.
        </Text>
      )}
    </Stack>
  );
}
