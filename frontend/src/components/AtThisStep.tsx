import { Anchor, Stack, Table, Text } from "@mantine/core";
import { Link } from "react-router";
import { useProfile, withProfile } from "../hooks/useProfile";
import { runDuration } from "../lib/format";
import type { PipelineEntry } from "../lib/review";
import { StatusBadge } from "./StatusBadge";

/** The albums at a step that don't wait on review (UI-REFRESH-24); read-only. */
export function AtThisStep({ entries }: { entries: readonly PipelineEntry[] }) {
  const { profile } = useProfile();
  return (
    <Stack gap="xs" mt="md" data-testid="at-this-step">
      <Text size="sm" fw={600}>
        At this step
      </Text>
      <Table>
        <Table.Tbody>
          {entries.map((e) => (
            <Table.Tr key={e.key} data-testid="pipeline-album">
              <Table.Td>{e.label}</Table.Td>
              <Table.Td>
                <StatusBadge status={e.state} />
              </Table.Td>
              <Table.Td>
                <Text size="xs" c="dimmed">
                  {runDuration(e.since)}
                </Text>
              </Table.Td>
              <Table.Td>
                <Anchor component={Link} to={withProfile(`/runs/${e.runId}`, profile)} size="sm">
                  Run
                </Anchor>
              </Table.Td>
            </Table.Tr>
          ))}
        </Table.Tbody>
      </Table>
    </Stack>
  );
}
