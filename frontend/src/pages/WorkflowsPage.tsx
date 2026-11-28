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
  TextInput,
  Title,
} from "@mantine/core";
import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Link, useNavigate } from "react-router";
import { api, ok } from "../api/client";
import { BeetsTerm } from "../components/BeetsTerm";
import { useProfile, withProfile } from "../hooks/useProfile";
import { workflowLink } from "../lib/review";

/** A file stem the server accepts (API-3, WORKFLOW-EDIT-3). */
export function nameProblem(name: string, taken: string[]): string | null {
  if (name === "") return null;
  if (/[/\\]/.test(name) || name.includes("..") || name.startsWith("."))
    return "Use a plain file name: no slashes, no leading dot.";
  if (taken.includes(name)) return "A workflow with this name already exists.";
  return null;
}

const editLink = (name: string, profile: string | null): string =>
  withProfile(`/workflow-files/${encodeURIComponent(name)}/edit`, profile);

/** The profile's workflows with validity and trust status (UI-SHELL-3, -4), each with an
 * editor link, and New workflow (WORKFLOW-EDIT-14). */
export function WorkflowsPage() {
  const { profile } = useProfile();
  const navigate = useNavigate();
  const [creating, setCreating] = useState(false);
  const [newName, setNewName] = useState("");
  const workflows = useQuery({
    queryKey: ["workflows", profile],
    enabled: profile !== null,
    queryFn: async () =>
      ok(await api.GET("/api/workflows", { params: { query: { profile: profile ?? "" } } })),
  });

  return (
    <Stack>
      <Group justify="space-between">
        <Title order={2}>Workflows</Title>
        <Button
          size="xs"
          variant="light"
          onClick={() => {
            setNewName("");
            setCreating(true);
          }}
          data-testid="new-workflow"
        >
          New workflow
        </Button>
      </Group>
      <Text size="sm" c="dimmed">
        Workflow files in this profile&apos;s <code>workflows/</code> folder. Their steps work on
        your <BeetsTerm concept="library">beets library</BeetsTerm>.
      </Text>
      {workflows.error && <Alert color="red">{workflows.error.message}</Alert>}
      {workflows.data?.length === 0 && <Text c="dimmed">No workflow files yet.</Text>}
      {workflows.data !== undefined && workflows.data.length > 0 && (
        <Table highlightOnHover data-testid="workflows">
          <Table.Thead>
            <Table.Tr>
              <Table.Th>Name</Table.Th>
              <Table.Th>Status</Table.Th>
              <Table.Th>Vars to set</Table.Th>
              <Table.Th />
            </Table.Tr>
          </Table.Thead>
          <Table.Tbody>
            {workflows.data.map((w) => (
              <Table.Tr key={w.path}>
                <Table.Td>
                  <Anchor component={Link} to={workflowLink(profile, w.name, { tab: "details" })}>
                    {w.name}
                  </Anchor>
                </Table.Td>
                <Table.Td>
                  <Group gap="xs">
                    <Badge color={w.valid ? "green" : "red"} variant="light">
                      {w.valid ? "valid" : "invalid"}
                    </Badge>
                    <Badge color={w.trusted ? "green" : "yellow"} variant="light">
                      {w.trusted ? "trusted" : "needs review"}
                    </Badge>
                  </Group>
                </Table.Td>
                <Table.Td>
                  <Text size="sm" ff="monospace">
                    {w.missing_vars?.join(", ")}
                  </Text>
                </Table.Td>
                <Table.Td>
                  <Anchor component={Link} to={editLink(w.name, profile)} size="sm">
                    Edit
                  </Anchor>
                </Table.Td>
              </Table.Tr>
            ))}
          </Table.Tbody>
        </Table>
      )}
      <Modal
        opened={creating}
        onClose={() => {
          setCreating(false);
        }}
        title="New workflow"
      >
        <NewWorkflow
          name={newName}
          setName={setNewName}
          taken={(workflows.data ?? []).map((w) => w.name)}
          onCreate={() => {
            setCreating(false);
            void navigate(editLink(newName, profile));
          }}
        />
      </Modal>
    </Stack>
  );
}

function NewWorkflow({
  name,
  setName,
  taken,
  onCreate,
}: {
  name: string;
  setName: (name: string) => void;
  taken: string[];
  onCreate: () => void;
}) {
  const problem = nameProblem(name, taken);
  return (
    <form
      onSubmit={(e) => {
        e.preventDefault();
        if (name !== "" && problem === null) onCreate();
      }}
    >
      <Stack>
        <TextInput
          label="File name"
          description="Saved as workflows/<name>.yaml in this profile, at the first save."
          value={name}
          onChange={(e) => {
            setName(e.currentTarget.value.trim());
          }}
          error={problem}
          data-autofocus
        />
        <Group justify="flex-end">
          <Button type="submit" disabled={name === "" || problem !== null}>
            Open editor
          </Button>
        </Group>
      </Stack>
    </form>
  );
}
