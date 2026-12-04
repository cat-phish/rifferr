import { Button, Group, Menu, Modal, Stack, Text } from "@mantine/core";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { api, ok } from "../api/client";
import type { components } from "../api/schema";
import { useProfile } from "../hooks/useProfile";
import { tc } from "../theme";

type Decision = components["schemas"]["DecisionOut"];

const UNDO_SAYS =
  "Its changes from that step on are undone, newest first, and it waits at that step again. " +
  "Remembered artist names stay: remove them in Settings.";

function useRefresh() {
  const queryClient = useQueryClient();
  return () => {
    for (const key of ["review", "pipeline", "run"])
      void queryClient.invalidateQueries({ queryKey: [key] });
  };
}

/** "Undo from here…": send one album back to a step it passed, its changes from there on
 * undone (UNDO-STEP-1, -4); the first item starts it over (UNDO-STEP-5). */
export function UndoAlbumMenu({
  runId,
  album,
  label,
}: {
  runId: string;
  album: string;
  label: string;
}) {
  const [opened, setOpened] = useState(false);
  const [step, setStep] = useState<{ id: string; startOver: boolean } | null>(null);
  const refresh = useRefresh();
  const targets = useQuery({
    queryKey: ["reopen-targets", runId, album],
    enabled: opened,
    retry: false,
    queryFn: async () =>
      ok(
        await api.GET("/api/runs/{run_id}/lanes/{album_id}/reopen", {
          params: { path: { run_id: runId, album_id: album } },
        }),
      ),
  });
  const reopen = useMutation({
    mutationFn: async (to: string) =>
      ok(
        await api.POST("/api/runs/{run_id}/lanes/{album_id}/reopen", {
          params: { path: { run_id: runId, album_id: album } },
          body: { to_step: to },
        }),
      ),
    onSuccess: () => {
      setStep(null);
      refresh();
    },
  });
  const steps = targets.data?.steps ?? [];
  const problem = targets.data?.problem ?? null;
  return (
    <>
      <Menu opened={opened} onChange={setOpened} position="bottom-end">
        <Menu.Target>
          <Button size="compact-xs" variant="subtle" data-testid="undo-album">
            Undo from here…
          </Button>
        </Menu.Target>
        <Menu.Dropdown>
          {problem && (
            <Menu.Label
              data-testid="undo-album-problem"
              style={{ whiteSpace: "normal", maxWidth: 260 }}
            >
              {problem}
            </Menu.Label>
          )}
          {targets.isError && <Menu.Label>{targets.error.message}</Menu.Label>}
          {steps.map((s) => (
            <Menu.Item
              key={s.id}
              disabled={problem !== null}
              data-testid={s.start_over ? "undo-start-over" : `undo-from-${s.id}`}
              onClick={() => {
                reopen.reset();
                setStep({ id: s.id, startOver: s.start_over });
              }}
            >
              {s.start_over ? "Start this album over" : `Undo from ${s.id}`}
            </Menu.Item>
          ))}
          {targets.isSuccess && steps.length === 0 && (
            <Menu.Label>No step to go back to</Menu.Label>
          )}
        </Menu.Dropdown>
      </Menu>
      <Modal
        opened={step !== null}
        onClose={() => {
          setStep(null);
        }}
        title={
          step?.startOver ? `Start ${label} over?` : `Send ${label} back to ${step?.id ?? ""}?`
        }
      >
        <Stack gap="sm">
          <Text size="sm">{UNDO_SAYS}</Text>
          {reopen.error && (
            <Text size="sm" style={{ color: tc("danger") }} data-testid="undo-album-error">
              {reopen.error.message}
            </Text>
          )}
          <Group justify="flex-end">
            <Button
              loading={reopen.isPending}
              data-testid="undo-album-confirm"
              onClick={() => {
                if (step) reopen.mutate(step.id);
              }}
            >
              {step?.startOver ? "Start over" : "Undo and send back"}
            </Button>
          </Group>
        </Stack>
      </Modal>
    </>
  );
}

function says(d: Decision): string {
  const albums = d.albums.length === 1 ? d.albums[0] : `${String(d.albums.length)} albums`;
  return `${d.label} (${d.step_id}) · ${albums ?? ""}`;
}

/** The header's "Undo <decision>" button and a menu of the latest 10 (UNDO-STEP-7). */
export function UndoDecisionButton() {
  const { profile } = useProfile();
  const refresh = useRefresh();
  const decisions = useQuery({
    queryKey: ["review", "decisions", profile],
    enabled: profile !== null,
    queryFn: async () =>
      ok(await api.GET("/api/decisions", { params: { query: { profile: profile ?? "" } } })),
  });
  const undo = useMutation({
    mutationFn: async (ids: string[]) =>
      ok(await api.POST("/api/decisions/undo", { body: { ids } })),
    onSuccess: refresh,
  });
  const list = decisions.data ?? [];
  const latest = list.find((d) => d.undoable);
  if (list.length === 0) return null;
  return (
    <Group gap={0} wrap="nowrap">
      <Button
        size="xs"
        variant="default"
        disabled={!latest}
        loading={undo.isPending}
        title={latest ? says(latest) : "Nothing to undo"}
        data-testid="undo-last"
        style={{ borderTopRightRadius: 0, borderBottomRightRadius: 0 }}
        onClick={() => {
          if (latest) undo.mutate(latest.ids);
        }}
        visibleFrom="sm"
      >
        Undo {latest?.label ?? ""}
      </Button>
      <Menu position="bottom-end" width={320}>
        <Menu.Target>
          <Button
            size="xs"
            variant="default"
            aria-label="Recent decisions"
            data-testid="undo-menu"
            style={{ borderTopLeftRadius: 0, borderBottomLeftRadius: 0 }}
          >
            ▾
          </Button>
        </Menu.Target>
        <Menu.Dropdown>
          <Menu.Label>Undo a recent decision</Menu.Label>
          {undo.error && (
            <Menu.Label style={{ color: tc("danger"), whiteSpace: "normal" }}>
              {undo.error.message}
            </Menu.Label>
          )}
          {undo.data?.failed && undo.data.failed.length > 0 && (
            <Menu.Label style={{ color: tc("danger"), whiteSpace: "normal" }}>
              Not undone: {undo.data.failed.join("; ")}
            </Menu.Label>
          )}
          {list.map((d) => (
            <Menu.Item
              key={d.id}
              disabled={!d.undoable}
              data-testid="undo-decision"
              onClick={() => {
                undo.mutate(d.ids);
              }}
            >
              <Text size="sm">{says(d)}</Text>
              {d.why && (
                <Text size="xs" c="dimmed">
                  {d.why}
                </Text>
              )}
            </Menu.Item>
          ))}
        </Menu.Dropdown>
      </Menu>
    </Group>
  );
}
