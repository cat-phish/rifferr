import { Alert, Button, Group, Stack, Text } from "@mantine/core";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { api, ok } from "../api/client";
import type { components } from "../api/schema";
import { jobOf, useMarkDecided } from "./Decided";
import { EditionComparePanel } from "./EditionPanel";
import { SearchLinkGroups } from "./SearchLinks";

type EditionReview = components["schemas"]["EditionReview"];
type Decision = "apply" | "keep" | "fail";

function text(value: unknown): string {
  return typeof value === "string" ? value : "";
}

/** A run album that has other copies in the library, waiting in the review queue
 * (F-EDITION-RENAMES EDITION-RENAMES-3, -5). Apply renames gives the run album its new
 * title now; the library copies' new titles wait for the named move, where they need
 * their own confirmation (-7). A blank suffix leaves that copy's title alone. */
export function EditionReviewView({ review }: { review: EditionReview }) {
  const queryClient = useQueryClient();
  const markDecided = useMarkDecided();
  const [typed, setTyped] = useState<Record<string, string>>({});
  const suffixes = { ...(review.suffixes ?? {}), ...typed };
  const decide = useMutation({
    mutationFn: async (decision: Decision) =>
      ok(
        await api.POST("/api/editions/{review_id}/decision", {
          params: { path: { review_id: review.id } },
          body: decision === "apply" ? { decision, suffixes } : { decision },
        }),
      ),
    onSuccess: (res) => {
      markDecided(jobOf(res));
      void queryClient.invalidateQueries({ queryKey: ["review"] });
    },
  });
  const copies = new Map(review.copies.map((c) => [c.copy, c]));
  const copyName = (copy: string) => {
    const name = copies.get(copy)?.label ?? `Album ${copy}`;
    return copy === review.album_id ? `${name} (this run)` : `${name} (in the library)`;
  };
  const links = (copy: string) => {
    const fields = copies.get(copy)?.fields ?? {};
    const year = typeof fields.year === "number" ? fields.year : null;
    const query = {
      artist: text(fields.albumartist) || text(fields.artist),
      album: review.search_albums?.[copy] ?? text(fields.album),
      year,
    };
    return <SearchLinkGroups groups={review.search_link_groups} query={query} />;
  };
  const libraryRenames = Object.entries(suffixes).some(
    ([copy, suffix]) => copy !== review.album_id && suffix.trim() !== "",
  );
  const busy = decide.isPending || decide.isSuccess;
  const button = (decision: Decision, label: string, color?: string) => (
    <Button
      size="xs"
      color={color}
      variant={decision === "apply" ? "filled" : "light"}
      disabled={busy && decide.variables !== decision}
      loading={decide.isPending && decide.variables === decision}
      onClick={() => {
        decide.mutate(decision);
      }}
    >
      {label}
    </Button>
  );
  return (
    <Stack gap="sm" data-testid="edition-review">
      {review.possible_duplicate && (
        <Alert color="yellow" p="xs" data-testid="edition-possible-duplicate">
          The titles differ: these may not be copies of one release.
        </Alert>
      )}
      <EditionComparePanel
        verdict={review.verdict}
        copyName={copyName}
        compare={async (source) =>
          ok(
            await api.POST("/api/editions/{review_id}/compare", {
              params: { path: { review_id: review.id } },
              body: { source },
            }),
          )
        }
        links={links}
        note={`Apply renames retitles this run's album now. Library copies are retitled and moved when you accept step ${review.move_with}.`}
        suffixes={suffixes}
        onSuffix={(copy, value) => {
          setTyped((t) => ({ ...t, [copy]: value }));
        }}
        disabled={busy}
      />
      {decide.error && <Alert color="red">{decide.error.message}</Alert>}
      {decide.isSuccess ? (
        <Text size="sm" c="dimmed" data-testid="decision-sent">
          {decide.variables === "apply"
            ? libraryRenames
              ? `Renaming. The library copies wait for step ${review.move_with}.`
              : "Renaming."
            : decide.variables === "keep"
              ? "Keeping the names."
              : "The album's lane failed."}
        </Text>
      ) : (
        <Group gap="xs">
          {button("apply", "Apply renames")}
          {button("keep", "Keep names")}
          {button("fail", "Fail album", "red")}
        </Group>
      )}
    </Stack>
  );
}
