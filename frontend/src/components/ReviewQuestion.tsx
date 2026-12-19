import { Alert, Anchor, Button, Group, Paper, Stack, Text, Textarea } from "@mantine/core";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { api, ok } from "../api/client";
import type { components } from "../api/schema";
import type { ChoiceReview } from "../api/types";
import { AIRequestPreview } from "./AISuggestions";

type ChoiceQuestion = components["schemas"]["ChoiceQuestion"];
/** Longest question the server accepts (REVIEW-ASK-1). */
export const QUESTION_MAX = 500;

/** "120 in / 40 out tokens, 0.0006 USD (estimated)", or "cached" (REVIEW-ASK-4). */
export function usageLine(q: ChoiceQuestion): string {
  if (q.cached) return "cached, no tokens used";
  // The shape of `usage_json` (backend ai/runner.py)
  const u = (q.usage ?? {}) as {
    input_tokens?: number | null;
    output_tokens?: number | null;
    cost?: string | null;
    currency?: string | null;
    cost_estimated?: boolean;
  };
  const tokens =
    u.input_tokens != null && u.output_tokens != null
      ? `${String(u.input_tokens)} in / ${String(u.output_tokens)} out tokens`
      : "token use unknown";
  if (u.cost == null) return tokens;
  return `${tokens}, ${u.cost} ${u.currency ?? ""}${u.cost_estimated === true ? " (estimated)" : ""}`;
}

/** One question to the AI about this review's album (F-REVIEW-ASK). The answer is text only:
 * it changes no choice, custom value or tag, and has no "Use" action (REVIEW-ASK-3). */
export function ReviewQuestion({ review }: { review: ChoiceReview }) {
  const queryClient = useQueryClient();
  const [open, setOpen] = useState(false);
  const [question, setQuestion] = useState("");
  const [previewOpen, setPreviewOpen] = useState(false);
  const ask = useMutation({
    mutationFn: async (text: string) =>
      ok(
        await api.POST("/api/choices/{review_id}/ask", {
          params: { path: { review_id: review.id } },
          body: { question: text },
        }),
      ),
    onSuccess: () => {
      setQuestion("");
    },
    onSettled: () => {
      void queryClient.invalidateQueries({ queryKey: ["review"] });
    },
  });
  if (review.ai_input == null) return null; // REVIEW-ASK-1: only steps with `with.ai`
  const questions = review.questions ?? [];
  const blank = question.trim() === "";
  return (
    <Stack gap={4} data-testid="review-question">
      {open ? (
        <Stack gap={4}>
          <Textarea
            size="xs"
            rows={3}
            label="Ask a question about this album"
            description={`${String(question.length)} / ${String(QUESTION_MAX)}`}
            maxLength={QUESTION_MAX}
            value={question}
            onChange={(e) => {
              setQuestion(e.currentTarget.value);
            }}
          />
          <Group gap="xs" justify="flex-end">
            <Anchor
              component="button"
              type="button"
              size="xs"
              disabled={blank}
              onClick={() => {
                setPreviewOpen(true);
              }}
            >
              Show what will be sent
            </Anchor>
            <Button
              size="xs"
              variant="light"
              disabled={blank}
              loading={ask.isPending}
              onClick={() => {
                ask.mutate(question);
              }}
            >
              Ask
            </Button>
          </Group>
        </Stack>
      ) : (
        <Anchor
          component="button"
          type="button"
          size="xs"
          onClick={() => {
            setOpen(true);
          }}
        >
          Ask a question
        </Anchor>
      )}
      {ask.error && <Alert color="red">{ask.error.message}</Alert>}
      {questions.map((q) => (
        <Paper key={q.id} withBorder p="xs" data-testid="review-answer">
          <Text size="xs" fw={600} style={{ whiteSpace: "pre-wrap" }}>
            {q.question}
          </Text>
          {q.error != null ? (
            <Text size="xs" c="red" data-testid="review-answer-error">
              The AI request failed: {q.error}
            </Text>
          ) : (
            <Text size="sm" style={{ whiteSpace: "pre-wrap" }}>
              {q.answer}
            </Text>
          )}
          {q.error == null && (
            <Text size="xs" c="dimmed">
              From {q.provider} ({q.model}), {usageLine(q)}.
            </Text>
          )}
        </Paper>
      ))}
      <AIRequestPreview
        profile={review.profile}
        task="review.ask"
        input={previewOpen ? { choice_id: review.id, question } : null}
        provider={review.ai_input.provider ?? null}
        cacheKey={`ask:${review.id}:${question}`}
        opened={previewOpen}
        onClose={() => {
          setPreviewOpen(false);
        }}
        title="What the question sends"
      />
    </Stack>
  );
}
