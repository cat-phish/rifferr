import { Alert, Button, Group, Text } from "@mantine/core";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { api, ok } from "../api/client";
import type { PipelineBatch } from "../api/types";
import { useProfile } from "../hooks/useProfile";
import { count } from "../lib/review";

/** "Waiting for batch: <step>, <N> albums, <when>" (F-BATCH-STEPS BATCH-STEPS-19). */
export function batchText(b: PipelineBatch): string {
  const when =
    b.running && b.chunk
      ? `running chunk ${String(b.chunk.n)} of ${String(b.chunk.of)}`
      : b.blocked_by === "review_active"
        ? `runs after ${b.idle_after} with no changes`
        : "runs when the queue is empty";
  return `Waiting for batch: ${b.step_id}, ${count(b.albums, "album")}, ${when}`;
}

/** One line per batch step with parked albums, with Run now (BATCH-STEPS-10, -19). The
 * list comes from `GET /api/pipeline`, which `batch.*` events refresh. */
export function BatchBanners({ batches }: { batches: readonly PipelineBatch[] }) {
  return batches.map((b) => <BatchBanner key={`${b.workflow}:${b.step_id}`} batch={b} />);
}

function BatchBanner({ batch }: { batch: PipelineBatch }) {
  const { profile } = useProfile();
  const queryClient = useQueryClient();
  const runNow = useMutation({
    mutationFn: async () =>
      ok(
        await api.POST("/api/pipeline/batch", {
          body: { profile: profile ?? "", workflow: batch.workflow, step_id: batch.step_id },
        }),
      ),
    onSuccess: () => void queryClient.invalidateQueries({ queryKey: ["pipeline"] }),
  });
  return (
    <Alert color="blue" py={6} data-testid="batch-banner">
      <Group justify="space-between" wrap="nowrap">
        <Text size="sm" data-testid="batch-text">
          {batchText(batch)}
        </Text>
        <Group gap="xs" wrap="nowrap">
          {runNow.error && (
            <Text size="xs" c="red">
              {runNow.error.message}
            </Text>
          )}
          <Button
            size="compact-xs"
            loading={runNow.isPending}
            onClick={() => {
              runNow.mutate();
            }}
            data-testid="batch-run-now"
          >
            Run now
          </Button>
        </Group>
      </Group>
    </Alert>
  );
}
