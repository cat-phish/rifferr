import { Alert, Button, Group, List, Stack, Text, TextInput } from "@mantine/core";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { api, ok } from "../api/client";
import type { MoveConflict } from "../api/types";
import { jobOf, useMarkDecided } from "./Decided";

type Decision = { decision: "retry" | "fail"; rename?: { album_id: string; album: string } };

/** An album that can't move yet, in the review queue (S-LIBRARY-MOVE LIBRARY-MOVE-5a).
 * "Retry" plans it again once the conflict is fixed and moves it at once if nothing
 * conflicts any more; "Fail" ends the album's lane. The rename actions change an album
 * title first, then retry: this album's, or the one in its destination folder
 * (F-EDITION-RENAMES EDITION-RENAMES-9). */
export function MoveConflictView({ conflict }: { conflict: MoveConflict }) {
  const queryClient = useQueryClient();
  const markDecided = useMarkDecided();
  const offer = conflict.rename ?? null;
  const blocker = offer?.blocker ?? null;
  const [own, setOwn] = useState(offer?.album ?? "");
  const [other, setOther] = useState(blocker?.album ?? "");
  const decide = useMutation({
    mutationFn: async (body: Decision) =>
      ok(
        await api.POST("/api/move-conflicts/{conflict_id}/decision", {
          params: { path: { conflict_id: conflict.id } },
          body,
        }),
      ),
    onSuccess: (res) => {
      markDecided(jobOf(res));
      void queryClient.invalidateQueries({ queryKey: ["review"] });
    },
  });
  const verb = conflict.settings.mode === "copy" ? "copied" : "moved";
  const sent = decide.variables;
  const loading = (decision: Decision["decision"], albumId?: string) =>
    decide.isPending && sent?.decision === decision && sent.rename?.album_id === albumId;
  const renameAndRetry = (albumId: string, title: string) => {
    decide.mutate({ decision: "retry", rename: { album_id: albumId, album: title.trim() } });
  };

  return (
    <Stack gap="sm" data-testid="move-conflict">
      <Text size="sm">{conflict.label}</Text>
      {conflict.src_dir && (
        <Text size="sm" ff="monospace" data-testid="move-folders">
          {conflict.src_dir} → {conflict.dst_dir}
        </Text>
      )}
      <Text size="sm" c="dimmed">
        Nothing was {verb}. Rifferr never overwrites or merges folders: fix what's listed, then
        retry.
        {conflict.attempts > 0 && ` Retried ${String(conflict.attempts)}×, still conflicting.`}
      </Text>
      <List size="sm" data-testid="move-conflicts">
        {conflict.conflicts.map((line) => (
          <List.Item key={line} ff="monospace">
            {line}
          </List.Item>
        ))}
      </List>
      {decide.error && <Alert color="red">{decide.error.message}</Alert>}
      {decide.isSuccess ? (
        <Text size="sm" c="dimmed" data-testid="decision-sent">
          {sent?.decision === "fail"
            ? "The album's lane failed."
            : sent?.rename
              ? "Renaming, then retrying the move."
              : "Retrying the move."}
        </Text>
      ) : (
        <>
          {offer ? (
            <Stack gap="xs" data-testid="move-renames">
              <Group gap="xs" align="flex-end">
                <TextInput
                  size="xs"
                  style={{ flex: 1 }}
                  label="This album's title"
                  value={own}
                  onChange={(e) => {
                    setOwn(e.currentTarget.value);
                  }}
                />
                <Button
                  size="xs"
                  variant="light"
                  disabled={decide.isPending || !own.trim()}
                  loading={loading("retry", conflict.album_id)}
                  onClick={() => {
                    renameAndRetry(conflict.album_id, own);
                  }}
                >
                  Rename this album and retry
                </Button>
              </Group>
              {blocker ? (
                <Group gap="xs" align="flex-end">
                  <TextInput
                    size="xs"
                    style={{ flex: 1 }}
                    label={`Title of the album in the way (${blocker.label})`}
                    value={other}
                    onChange={(e) => {
                      setOther(e.currentTarget.value);
                    }}
                  />
                  <Button
                    size="xs"
                    variant="light"
                    disabled={decide.isPending || !other.trim()}
                    loading={loading("retry", blocker.album_id)}
                    onClick={() => {
                      renameAndRetry(blocker.album_id, other);
                    }}
                  >
                    Rename the album in the way and retry
                  </Button>
                </Group>
              ) : (
                offer.blocker_reason && (
                  <Text size="xs" c="dimmed" data-testid="blocker-reason">
                    The album in the way can't be renamed here: {offer.blocker_reason}.
                  </Text>
                )
              )}
            </Stack>
          ) : (
            <Text size="xs" c="dimmed" data-testid="no-rename-offer">
              This card was made before rename actions existed. Retry once to get them.
            </Text>
          )}
          <Group gap="xs" justify="flex-end">
            <Button
              size="xs"
              disabled={decide.isPending}
              loading={loading("retry")}
              onClick={() => {
                decide.mutate({ decision: "retry" });
              }}
            >
              Retry
            </Button>
            <Button
              size="xs"
              variant="light"
              color="red"
              disabled={decide.isPending}
              loading={loading("fail")}
              onClick={() => {
                decide.mutate({ decision: "fail" });
              }}
            >
              Fail album
            </Button>
          </Group>
        </>
      )}
    </Stack>
  );
}
