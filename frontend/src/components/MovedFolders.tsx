import { Stack, Text } from "@mantine/core";
import { useQuery } from "@tanstack/react-query";
import { api, ok } from "../api/client";
import type { LogLine } from "../lib/runState";
import { folders } from "./FileChangeSetView";

/** Each album folder this run moved, old -> new, and the albums its move left where they
 * are (LIBRARY-HUB-21a, -22). */
export function MovedFolders({
  runId,
  refresh,
  notMoved,
}: {
  runId: string;
  refresh: string;
  notMoved: LogLine[];
}) {
  const changes = useQuery({
    queryKey: ["run-moved", runId, refresh],
    retry: false,
    queryFn: async ({ signal }) =>
      ok(
        await api.GET("/api/runs/{run_id}/changes", {
          params: { path: { run_id: runId }, query: { limit: 200 } },
          signal,
        }),
      ),
  });
  const moved = (changes.data?.items ?? []).filter(
    (c) => c.state === "applied" && (c.changeset.files ?? []).length > 0,
  );
  if (moved.length === 0 && notMoved.length === 0) return null;
  return (
    <Stack gap={4} data-testid="moved-folders">
      {moved.length > 0 && <Text fw={600}>Moved folders</Text>}
      {moved.map((c) => {
        const { from, to } = folders(c.changeset.files ?? []);
        return (
          <Text key={c.changeset.id} size="sm" ff="monospace" data-testid="moved-folder">
            {from} → {to}
          </Text>
        );
      })}
      {notMoved.length > 0 && <Text fw={600}>Not moved</Text>}
      {notMoved.map((l) => (
        <Text key={l.seq} size="sm" data-testid="not-moved">
          {l.text}
        </Text>
      ))}
    </Stack>
  );
}
