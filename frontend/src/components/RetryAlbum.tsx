import { Alert, Anchor, Button, Group, List, Modal, Stack, Text } from "@mantine/core";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router";
import { api, ok } from "../api/client";
import { useProfile, withProfile } from "../hooks/useProfile";
import { tc } from "../theme";

const FIX_FIRST =
  "Fix the cause first: the step runs again with the workflow as it was when the run started.";

type WorkflowText = "stored" | "current";

function useRefresh(runId?: string) {
  const queryClient = useQueryClient();
  return () => {
    void queryClient.invalidateQueries({ queryKey: ["pipeline"] });
    if (runId) void queryClient.invalidateQueries({ queryKey: ["run", runId] });
  };
}

/** "Retry from <step>" for one failed album, asking first (F-LANE-RETRY LANE-RETRY-6).
 * When the workflow file changed since the run started, the dialog also offers the
 * current workflow, greyed out with the reason when it can't be used (-2a). */
export function RetryAlbumButton({
  runId,
  album,
  label,
  step,
}: {
  runId: string;
  album: string;
  label: string;
  step: string;
}) {
  const [open, setOpen] = useState(false);
  const refresh = useRefresh(runId);
  const check = useQuery({
    queryKey: ["retry-check", runId, album],
    enabled: open,
    retry: false,
    queryFn: async () =>
      ok(
        await api.GET("/api/runs/{run_id}/retry-check", {
          params: { path: { run_id: runId }, query: { album } },
        }),
      ),
  });
  const retry = useMutation({
    mutationFn: async (workflow: WorkflowText) =>
      ok(
        await api.POST("/api/runs/{run_id}/lanes/{album_id}/retry", {
          params: { path: { run_id: runId, album_id: album } },
          body: { workflow },
        }),
      ),
    onSuccess: () => {
      setOpen(false);
      refresh();
    },
  });
  const current = check.data?.current;
  return (
    <>
      <Button
        size="compact-xs"
        variant="light"
        data-testid="retry-album"
        onClick={() => {
          retry.reset();
          setOpen(true);
        }}
      >
        Retry from {step}
      </Button>
      <Modal
        opened={open}
        onClose={() => {
          setOpen(false);
        }}
        title={`Retry ${label} from ${step}?`}
      >
        <Stack gap="sm">
          {check.data?.error && (
            <Text size="sm" style={{ color: tc("danger") }} data-testid="retry-error">
              {check.data.error}
            </Text>
          )}
          <Text size="sm">{FIX_FIRST}</Text>
          {check.data && !check.data.retryable && <Alert color="orange">{check.data.reason}</Alert>}
          {current?.changed && !current.allowed && (
            <Text size="xs" c="dimmed" data-testid="retry-current-reason">
              Can't use the current workflow: {current.reason}
            </Text>
          )}
          {retry.error && (
            <Text size="sm" style={{ color: tc("danger") }}>
              {retry.error.message}
            </Text>
          )}
          <Group justify="flex-end">
            {current?.changed && (
              <Button
                variant="default"
                disabled={!current.allowed}
                loading={retry.isPending && retry.variables === "current"}
                onClick={() => {
                  retry.mutate("current");
                }}
                data-testid="retry-current"
              >
                Retry with the current workflow
              </Button>
            )}
            <Button
              disabled={!check.data?.retryable}
              loading={retry.isPending && retry.variables === "stored"}
              onClick={() => {
                retry.mutate("stored");
              }}
              data-testid="retry-confirm"
            >
              Retry
            </Button>
          </Group>
        </Stack>
      </Modal>
    </>
  );
}

/** "Retry all N from <step>": every retryable failed album at a step (LANE-RETRY-8). */
export function RetryAllButton({
  workflow,
  step,
  labels,
}: {
  workflow: string;
  step: string;
  labels: readonly string[];
}) {
  const { profile } = useProfile();
  const [open, setOpen] = useState(false);
  const refresh = useRefresh();
  const retry = useMutation({
    mutationFn: async (text: WorkflowText) =>
      ok(
        await api.POST("/api/pipeline/retry", {
          body: { profile: profile ?? "", workflow, step_id: step, workflow_text: text },
        }),
      ),
    onSuccess: (out) => {
      refresh();
      if (out.skipped.length === 0) setOpen(false);
    },
  });
  return (
    <>
      <Button
        size="compact-xs"
        variant="light"
        data-testid="retry-all"
        onClick={() => {
          retry.reset();
          setOpen(true);
        }}
      >
        Retry all {labels.length} from {step}
      </Button>
      <Modal
        opened={open}
        onClose={() => {
          setOpen(false);
        }}
        title={`Retry ${String(labels.length)} albums from ${step}?`}
      >
        <Stack gap="sm">
          <List size="sm">
            {labels.map((l) => (
              <List.Item key={l}>{l}</List.Item>
            ))}
          </List>
          <Text size="sm">{FIX_FIRST}</Text>
          {retry.data && retry.data.skipped.length > 0 && (
            <Alert color="orange" data-testid="retry-skipped">
              {retry.data.albums.length} retried. Not retried:
              <List size="sm">
                {retry.data.skipped.map((s) => (
                  <List.Item key={`${s.run_id}:${s.album}`}>
                    {s.label}: {s.reason}
                  </List.Item>
                ))}
              </List>
            </Alert>
          )}
          {retry.error && (
            <Text size="sm" style={{ color: tc("danger") }}>
              {retry.error.message}
            </Text>
          )}
          <Group justify="flex-end">
            <Button
              variant="default"
              loading={retry.isPending && retry.variables === "current"}
              onClick={() => {
                retry.mutate("current");
              }}
            >
              Retry with the current workflow
            </Button>
            <Button
              loading={retry.isPending && retry.variables === "stored"}
              onClick={() => {
                retry.mutate("stored");
              }}
              data-testid="retry-all-confirm"
            >
              Retry all
            </Button>
          </Group>
        </Stack>
      </Modal>
    </>
  );
}

/** "Import again" for an album that failed in a run-level step (LANE-RETRY-5). */
export function ImportAgainButton({ workflow, input }: { workflow: string; input: string }) {
  const { profile } = useProfile();
  const refresh = useRefresh();
  const again = useMutation({
    mutationFn: async () =>
      ok(await api.POST("/api/runs", { body: { profile: profile ?? "", workflow, input } })),
    onSuccess: refresh,
  });
  if (again.isSuccess)
    return (
      <Text size="xs" c="dimmed">
        Started.
      </Text>
    );
  return (
    <Stack gap={2}>
      <Button
        size="compact-xs"
        variant="light"
        loading={again.isPending}
        onClick={() => {
          again.mutate();
        }}
        data-testid="import-again"
      >
        Import again
      </Button>
      {again.error && (
        <Text size="xs" style={{ color: tc("danger") }}>
          {again.error.message}
        </Text>
      )}
    </Stack>
  );
}

/** The album's folder as the library reports it now (LANE-RETRY-7). */
export function AlbumLocation({ album }: { album: string }) {
  const { profile } = useProfile();
  const pending = album.startsWith("pending:");
  const found = useQuery({
    queryKey: ["album-location", profile, album],
    enabled: profile !== null && !pending,
    retry: false,
    queryFn: async () =>
      ok(
        await api.GET("/api/profiles/{profile}/library", {
          params: {
            path: { profile: profile ?? "" },
            query: { album, scope: "album", include_items: false, include_art_hash: false },
          },
        }),
      ),
  });
  let text: string;
  if (pending) text = "not imported";
  else if (found.isError) text = "unknown";
  else if (!found.data) text = "…";
  else text = found.data.albums[0]?.path ?? "not in the library";
  const inLibrary = found.data?.albums[0] !== undefined;
  return (
    <Group gap={6} wrap="nowrap">
      <Text size="xs" c="dimmed" ff="monospace" data-testid="failed-location">
        {text}
      </Text>
      {inLibrary && (
        <Anchor
          component={Link}
          size="xs"
          to={`${withProfile("/library", profile)}${profile === null ? "?" : "&"}query=${encodeURIComponent(`id:${album}`)}`}
          data-testid="failed-library-link"
        >
          In the library
        </Anchor>
      )}
    </Group>
  );
}
