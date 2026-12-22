import { Alert, Badge, Button, Group, Stack, Table, Text, TextInput } from "@mantine/core";
import { useMutation } from "@tanstack/react-query";
import { useState, type ReactNode } from "react";
import { api, ok } from "../api/client";
import type { components } from "../api/schema";
import type { ImportDecision } from "../api/types";

type S = components["schemas"];
type Verdict = S["EditionVerdict"];
type Hit = S["SignalHit"];

/** Each copy's suggested suffix: the AI's when it was asked, otherwise the rules'
 * (EDITION-COMPARE-10). */
export function suggestedSuffixes(verdict: Verdict | null | undefined): Record<string, string> {
  const out: Record<string, string> = {};
  for (const c of verdict?.copies ?? []) out[c.copy] = c.suffix ?? "";
  for (const a of verdict?.ai ?? []) out[a.copy] = a.suffix ?? "";
  return out;
}

/** The suffixes to send with Keep both: only filled-in ones (EDITION-COMPARE-11). */
export function filledSuffixes(suffixes: Record<string, string>): Record<string, string> | null {
  const kept = Object.entries(suffixes).filter(([, v]) => v.trim() !== "");
  return kept.length === 0 ? null : Object.fromEntries(kept);
}

/** A duplicate's copy as the import card names it. */
export function importCopyName(decision: ImportDecision, copy: string): string {
  if (copy === "new") return "New folder";
  const album = (decision.duplicates ?? []).find((a) => a.id === copy);
  const title = [album?.fields.albumartist, album?.fields.album].filter(Boolean).map(String);
  return title.length > 0 ? `${title.join(" - ")} (in the library)` : `Album ${copy}`;
}

function hits(list: Hit[]): string {
  return list.map((h) => `${h.label}: ${h.evidence}`).join("; ");
}

/** How the copies of an album differ, and the title suffix each would get
 * (F-EDITION-COMPARE EDITION-COMPARE-10). Shared by the duplicate card and the Edition
 * review card (F-EDITION-RENAMES EDITION-RENAMES-3); ``note`` says when a suffix applies.
 * ``compare`` queues Compare again or Ask AI; ``links`` adds search links under a copy. */
export function EditionComparePanel({
  verdict,
  copyName,
  compare: queue,
  links,
  note,
  suffixes,
  onSuffix,
  disabled,
}: {
  verdict: Verdict | null;
  copyName: (copy: string) => string;
  compare: (source: "rules" | "ai") => Promise<unknown>;
  links?: (copy: string) => ReactNode;
  note: string;
  suffixes: Record<string, string>;
  onSuffix: (copy: string, value: string) => void;
  disabled: boolean;
}) {
  // The AI answer as it was when Ask AI was pressed; the job is done once it changes.
  const [askedAt, setAskedAt] = useState<string | null>(null);
  const aiKey = JSON.stringify([verdict?.ai ?? null, verdict?.ai_error ?? null]);
  const waitingForAI = askedAt !== null && askedAt === aiKey;
  const compare = useMutation({
    mutationFn: queue,
    onSuccess: (_res, source) => {
      if (source === "ai") setAskedAt(aiKey);
    },
  });
  if (verdict === null) return null; // no editions.rules in the profile
  const ai = new Map((verdict.ai ?? []).map((a) => [a.copy, a]));
  return (
    <Stack gap={6} data-testid="edition-panel">
      <Group gap="xs" justify="space-between">
        <Text size="sm" fw={500}>
          Edition
        </Text>
        <Group gap="xs">
          <Button
            size="xs"
            variant="light"
            color="gray"
            disabled={disabled}
            loading={compare.isPending && compare.variables === "rules"}
            onClick={() => {
              compare.mutate("rules");
            }}
          >
            Compare again
          </Button>
          {verdict.ai_available && (
            <Button
              size="xs"
              variant="light"
              disabled={disabled}
              loading={(compare.isPending && compare.variables === "ai") || waitingForAI}
              onClick={() => {
                compare.mutate("ai");
              }}
            >
              {verdict.ai ? "Ask AI again" : "Ask AI"}
            </Button>
          )}
        </Group>
      </Group>
      {verdict.error ? (
        <Alert color="red" p="xs" data-testid="edition-error">
          {verdict.error}
        </Alert>
      ) : verdict.sure ? (
        <Alert color="green" p="xs" data-testid="edition-sure">
          Copies can be told apart.
        </Alert>
      ) : (
        <Alert color="yellow" p="xs" data-testid="edition-unsure">
          {verdict.reason ?? "The rules aren't sure."}
        </Alert>
      )}
      {waitingForAI && (
        <Text size="xs" c="dimmed" data-testid="edition-ai-running">
          Asking the AI; its answer appears here.
        </Text>
      )}
      {verdict.ai_error && (
        <Alert color="yellow" p="xs" data-testid="edition-ai-error">
          AI comparison failed: {verdict.ai_error}
        </Alert>
      )}
      {compare.error && <Alert color="red">{compare.error.message}</Alert>}
      {(verdict.copies ?? []).length > 0 && (
        <Table withRowBorders={false} verticalSpacing={2} data-testid="edition-copies">
          <Table.Thead>
            <Table.Tr>
              <Table.Th>Copy</Table.Th>
              <Table.Th>Sets it apart</Table.Th>
              <Table.Th>Title suffix</Table.Th>
            </Table.Tr>
          </Table.Thead>
          <Table.Tbody>
            {(verdict.copies ?? []).map((c) => {
              const answer = ai.get(c.copy);
              return (
                <Table.Tr key={c.copy} data-testid={`edition-copy-${c.copy}`}>
                  <Table.Td>
                    <Text size="sm">{copyName(c.copy)}</Text>
                    {(c.notes ?? []).map((n) => (
                      <Text key={n} size="xs" c="dimmed">
                        {n}
                      </Text>
                    ))}
                    {links?.(c.copy)}
                  </Table.Td>
                  <Table.Td>
                    <Stack gap={2}>
                      {(c.distinguishing ?? []).length > 0 ? (
                        <Text size="sm">{hits(c.distinguishing ?? [])}</Text>
                      ) : (
                        <Text size="sm" c="dimmed">
                          nothing the rules see
                        </Text>
                      )}
                      {(c.shared ?? []).length > 0 && (
                        <Text size="xs" c="dimmed">
                          Shared with the others: {hits(c.shared ?? [])}
                        </Text>
                      )}
                      {answer && (
                        <Group gap={4} data-testid="edition-ai-answer">
                          <Badge size="xs" variant="light">
                            AI {String(Math.round(answer.confidence * 100))}%
                          </Badge>
                          <Text size="xs">
                            {answer.label ?? "no label"}: {answer.reason}
                          </Text>
                        </Group>
                      )}
                    </Stack>
                  </Table.Td>
                  <Table.Td>
                    <TextInput
                      size="xs"
                      aria-label={`Title suffix for ${copyName(c.copy)}`}
                      placeholder="no rename"
                      value={suffixes[c.copy] ?? ""}
                      disabled={disabled}
                      onChange={(e) => {
                        onSuffix(c.copy, e.currentTarget.value);
                      }}
                    />
                  </Table.Td>
                </Table.Tr>
              );
            })}
          </Table.Tbody>
        </Table>
      )}
      <Text size="xs" c="dimmed">
        {note}
      </Text>
    </Stack>
  );
}

/** The duplicate card's Edition panel (EDITION-COMPARE-10, -11). */
export function EditionPanel({
  decision,
  ...rest
}: {
  decision: ImportDecision;
  suffixes: Record<string, string>;
  onSuffix: (copy: string, value: string) => void;
  disabled: boolean;
}) {
  return (
    <EditionComparePanel
      verdict={decision.edition ?? null}
      copyName={(copy) => importCopyName(decision, copy)}
      compare={async (source) =>
        ok(
          await api.POST("/api/imports/{decision_id}/edition", {
            params: { path: { decision_id: decision.id } },
            body: { source },
          }),
        )
      }
      note="A suffix is only proposed: after Keep both, each rename waits in the review queue."
      {...rest}
    />
  );
}
