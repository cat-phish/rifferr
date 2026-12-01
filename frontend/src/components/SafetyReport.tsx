import { Alert, List, Text } from "@mantine/core";
import type { SafetyFinding } from "../api/types";

/** The static safety report (SECURITY-11), shown in full, also when empty (UI-SHELL-4). */
export function SafetyReport({ findings }: { findings: SafetyFinding[] }) {
  if (findings.length === 0) {
    return <Text size="sm">No findings: this workflow runs no commands and reads no secrets.</Text>;
  }
  return (
    <List size="sm" spacing={4} data-testid="safety">
      {findings.map((f, i) => (
        <List.Item key={`${f.step_id}-${String(i)}`}>
          <Text span fw={600}>
            [{f.step_id}] {f.kind}
          </Text>
          {f.workflow && (
            <Text span size="xs" c="dimmed" ml={4}>
              (in {f.workflow})
            </Text>
          )}
          :{" "}
          <Text span ff="monospace">
            {f.detail}
          </Text>
        </List.Item>
      ))}
    </List>
  );
}

/** Likely mistakes that don't make the workflow invalid (WORKFLOW-EDIT-18); nothing when none. */
export function WorkflowWarnings({ warnings }: { warnings: string[] }) {
  if (warnings.length === 0) return null;
  return (
    <Alert color="yellow" title="Warnings" data-testid="workflow-warnings">
      <List size="sm" spacing={4}>
        {warnings.map((w) => (
          <List.Item key={w}>{w}</List.Item>
        ))}
      </List>
    </Alert>
  );
}
