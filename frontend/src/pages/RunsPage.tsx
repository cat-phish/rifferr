import {
  Alert,
  Anchor,
  Badge,
  Button,
  Group,
  Modal,
  Stack,
  Table,
  Text,
  Title,
} from "@mantine/core";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router";
import { api, ok } from "../api/client";
import { StatusBadge } from "../components/StatusBadge";
import { useProfile, withProfile } from "../hooks/useProfile";
import { duration, time } from "../lib/format";

const UNFINISHED = new Set(["queued", "running", "waiting_review"]);

/** "Cancel all unfinished (N)" with a confirmation (API-7a); N counts up to 500 runs. */
function CancelAll({ profile, workflow }: { profile: string; workflow?: string }) {
  const queryClient = useQueryClient();
  const [confirming, setConfirming] = useState(false);
  const all = useQuery({
    queryKey: ["runs", profile, workflow ?? null, "unfinished"],
    queryFn: async () =>
      ok(await api.GET("/api/runs", { params: { query: { profile, limit: 500, workflow } } })),
  });
  const n = (all.data ?? []).filter((r) => UNFINISHED.has(r.state)).length;
  const cancel = useMutation({
    mutationFn: async () =>
      ok(
        await api.POST("/api/runs/cancel-all", {
          body: { profile, workflow: workflow ?? null },
        }),
      ),
    onSuccess: async () => {
      setConfirming(false);
      await queryClient.invalidateQueries({ queryKey: ["runs", profile] });
    },
  });
  if (n === 0) return null;
  const which = workflow === undefined ? `of profile ${profile}` : `of ${workflow}`;
  return (
    <>
      <Button
        size="xs"
        color="red"
        variant="light"
        data-testid="cancel-all"
        onClick={() => {
          setConfirming(true);
        }}
      >
        Cancel all unfinished ({n})
      </Button>
      <Modal
        opened={confirming}
        onClose={() => {
          setConfirming(false);
        }}
        title="Cancel all unfinished runs"
      >
        <Stack>
          <Text size="sm">
            Cancel {n} queued, running or waiting run{n === 1 ? "" : "s"} {which}? Their waiting
            proposals are rejected and their open reviews cancelled. Imported albums stay in the
            library; undo an import from the dashboard.
          </Text>
          {cancel.error && <Alert color="red">{cancel.error.message}</Alert>}
          <Group justify="flex-end">
            <Button
              variant="default"
              onClick={() => {
                setConfirming(false);
              }}
            >
              Keep them
            </Button>
            <Button
              color="red"
              loading={cancel.isPending}
              data-testid="cancel-all-confirm"
              onClick={() => {
                cancel.mutate();
              }}
            >
              Cancel {n} run{n === 1 ? "" : "s"}
            </Button>
          </Group>
        </Stack>
      </Modal>
    </>
  );
}

function basename(path: string): string {
  return path.replace(/\/+$/, "").split("/").pop() ?? path;
}

/** Recent runs, refreshed live from /api/events by the app shell (UI-SHELL-9); with
 * `workflow`, only that workflow's, inside its page (UI-REFRESH-23). */
export function RunsPage({ workflow }: { workflow?: string } = {}) {
  const { profile } = useProfile();
  const runs = useQuery({
    queryKey: ["runs", profile, workflow ?? null],
    enabled: profile !== null,
    queryFn: async () =>
      ok(await api.GET("/api/runs", { params: { query: { profile, limit: 50, workflow } } })),
  });

  return (
    <Stack>
      <Group justify="space-between">
        {workflow === undefined ? <Title order={2}>Runs</Title> : <span />}
        {profile !== null && <CancelAll profile={profile} workflow={workflow} />}
      </Group>
      {runs.data?.length === 0 && (
        <Text c="dimmed">
          No runs yet. Start one from{" "}
          <Anchor component={Link} to={withProfile("/workflows", profile)}>
            Workflows
          </Anchor>
          .
        </Text>
      )}
      {runs.data !== undefined && runs.data.length > 0 && (
        <Table highlightOnHover data-testid="runs">
          <Table.Thead>
            <Table.Tr>
              <Table.Th>Workflow</Table.Th>
              <Table.Th>State</Table.Th>
              <Table.Th>Trigger</Table.Th>
              <Table.Th>Started</Table.Th>
              <Table.Th>Duration</Table.Th>
            </Table.Tr>
          </Table.Thead>
          <Table.Tbody>
            {runs.data.map((r) => (
              <Table.Tr key={r.id}>
                <Table.Td>
                  <Anchor component={Link} to={withProfile(`/runs/${r.id}`, profile)}>
                    {r.workflow ?? r.id}
                  </Anchor>
                </Table.Td>
                <Table.Td>
                  <StatusBadge status={r.state} />
                </Table.Td>
                <Table.Td>
                  <Badge variant="light" color="gray">
                    {r.trigger}
                  </Badge>
                  {r.input && (
                    <Text size="xs" c="dimmed" ff="monospace" title={r.input}>
                      {basename(r.input)}
                    </Text>
                  )}
                </Table.Td>
                <Table.Td>{time(r.started_at ?? r.created_at)}</Table.Td>
                <Table.Td>{duration(r.started_at, r.finished_at)}</Table.Td>
              </Table.Tr>
            ))}
          </Table.Tbody>
        </Table>
      )}
    </Stack>
  );
}
