import { Alert, Badge, Button, Group, List, Modal, Paper, Stack, Text, Title } from "@mantine/core";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useRef, useState } from "react";
import { api, ok } from "../api/client";
import type { AIReviewStatus, AIWorkflowReview as Review } from "../api/types";
import { AIPreviewDetails } from "./AISuggestions";

const SEVERITY_COLOR = { info: "blue", warning: "yellow", danger: "red" } as const;

/** The cached AI review status for one content hash (AI-SAFETY-REVIEW-6). */
export function useAIReviewStatus(profile: string, name: string, sha256: string) {
  return useQuery({
    queryKey: ["ai-review", profile, name, sha256],
    queryFn: async () =>
      ok(
        await api.GET("/api/workflows/{name}/ai-review", {
          params: { path: { name }, query: { profile, sha256 } },
        }),
      ),
  });
}

/**
 * The advisory AI review on the trust panel (F-AI-SAFETY-REVIEW): Explain with AI, a
 * preview of exactly what is sent, then the answer under a heading that says it can be
 * wrong. It sits below the static report and never changes trust (AI-SAFETY-REVIEW-7, -8).
 */
export function AIWorkflowReview({
  profile,
  name,
  sha256,
  status,
  previewOpen,
  setPreviewOpen,
}: {
  profile: string;
  name: string;
  sha256: string;
  status: AIReviewStatus | undefined;
  previewOpen: boolean;
  setPreviewOpen: (open: boolean) => void;
}) {
  const queryClient = useQueryClient();
  const abort = useRef<AbortController | null>(null);
  const [cancelled, setCancelled] = useState(false);
  const preview = useQuery({
    queryKey: ["ai-review-preview", profile, name, sha256],
    enabled: previewOpen,
    retry: false,
    queryFn: async () =>
      ok(
        await api.POST("/api/workflows/{name}/ai-review/preview", {
          params: { path: { name }, query: { profile } },
          body: { sha256 },
        }),
      ),
  });
  const run = useMutation({
    mutationFn: async () => {
      abort.current = new AbortController();
      return ok(
        await api.POST("/api/workflows/{name}/ai-review", {
          params: { path: { name }, query: { profile } },
          body: { sha256 },
          signal: abort.current.signal,
        }),
      );
    },
    onSuccess: (review) => {
      queryClient.setQueryData<AIReviewStatus>(["ai-review", profile, name, sha256], {
        configured: true,
        review,
      });
    },
  });

  if (status === undefined || !status.configured) return null;
  const review = status.review ?? null;
  const outdated = review !== null && !review.current;
  const send = (): void => {
    setPreviewOpen(false);
    setCancelled(false);
    run.mutate();
  };

  return (
    <Stack gap="xs" data-testid="ai-review">
      <Title order={4}>AI explanation</Title>
      <Text size="xs" c="dimmed">
        Advisory only. An AI can be wrong, and a workflow file can contain text written to mislead
        it. The safety report above is what Rifferr found itself; read it whatever the AI says. The
        AI never trusts a workflow.
      </Text>
      {outdated && (
        <Alert color="yellow" data-testid="ai-review-outdated">
          Out of date: the workflow, a workflow it calls or a script it uses changed since this
          review. Run it again to cover the current files.
        </Alert>
      )}
      {(review === null || outdated) && !run.isPending && (
        <Group>
          <Button
            variant="light"
            size="xs"
            onClick={() => {
              setPreviewOpen(true);
            }}
            data-testid="ai-review-start"
          >
            {run.isError ? "Try again" : "Explain with AI"}
          </Button>
        </Group>
      )}
      {run.isPending && (
        <Group>
          <Text size="sm">Asking the AI…</Text>
          <Button
            variant="subtle"
            size="compact-xs"
            onClick={() => {
              setCancelled(true);
              abort.current?.abort();
            }}
          >
            Cancel
          </Button>
        </Group>
      )}
      {run.isError && !cancelled && (
        <Alert color="red" data-testid="ai-review-error">
          The AI review failed: {run.error.message}. You can still trust the workflow yourself.
        </Alert>
      )}
      {review !== null && <ReviewBody review={review} />}
      <Modal
        opened={previewOpen}
        onClose={() => {
          setPreviewOpen(false);
        }}
        title="What the AI review sends"
        size="lg"
      >
        <Stack>
          {preview.error && <Alert color="red">{preview.error.message}</Alert>}
          {preview.data && <AIPreviewDetails p={preview.data} />}
          <Group justify="flex-end">
            <Button
              variant="default"
              onClick={() => {
                setPreviewOpen(false);
              }}
            >
              Cancel
            </Button>
            <Button onClick={send} disabled={preview.data === undefined} data-testid="ai-send">
              Send
            </Button>
          </Group>
        </Stack>
      </Modal>
    </Stack>
  );
}

function ReviewBody({ review }: { review: Review }) {
  const r = review.review;
  return (
    <Paper withBorder p="sm" data-testid="ai-review-body">
      <Stack gap="xs">
        <Text size="xs" c="dimmed">
          From {review.provider} ({review.model}), {new Date(review.created_at).toLocaleString()}.
        </Text>
        <Text size="sm">{r.summary}</Text>
        {(r.concerns ?? []).length > 0 && (
          <List size="sm" spacing={4} data-testid="ai-concerns">
            {(r.concerns ?? []).map((c, i) => (
              <List.Item key={i}>
                <Badge size="xs" variant="light" color={SEVERITY_COLOR[c.severity]} mr={4}>
                  {c.severity}
                </Badge>
                {c.step_id != null && (
                  <Text span fw={600}>
                    [{c.step_id}]{" "}
                  </Text>
                )}
                {c.text}
              </List.Item>
            ))}
          </List>
        )}
        {(r.steps ?? []).length > 0 && (
          <List size="sm" spacing={2}>
            {(r.steps ?? []).map((s) => (
              <List.Item key={s.step_id}>
                <Text span ff="monospace">
                  {s.step_id}
                </Text>
                : {s.explanation}
              </List.Item>
            ))}
          </List>
        )}
      </Stack>
    </Paper>
  );
}
