import { Alert, Anchor, Badge, Button, Group, Modal, Stack, Text, Title } from "@mantine/core";
import { useDebouncedValue } from "@mantine/hooks";
import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { Link, useBlocker, useParams } from "react-router";
import { ApiError, api, ok } from "../api/client";
import type { WorkflowDetail } from "../api/types";
import { ErrorList } from "../components/ErrorList";
import { SafetyReport, WorkflowWarnings } from "../components/SafetyReport";
import { YamlEditor } from "../components/YamlEditor";
import { useProfile } from "../hooks/useProfile";
import { workflowLink } from "../lib/review";
import { Review } from "./WorkflowPage";

/** WORKFLOW-EDIT-9: check this long after typing stops. */
export const CHECK_DELAY_MS = 400;

/** WORKFLOW-EDIT-14: the starter a new workflow opens on; written at the first save. */
export function starter(name: string): string {
  return `# A new workflow. Steps run in order for each album.
# Step types: docs/architecture.md §5 and docs/specs/steps/.
name: ${name}
steps:
  - id: import
    uses: beets.import
`;
}

/** Edit a workflow file's YAML in the browser (F-WORKFLOW-EDIT). */
export function WorkflowEditPage() {
  const { name = "" } = useParams();
  return <WorkflowEditor name={name} />;
}

/** The editor itself, on its own page or as the workflow page's Edit tab
 * (WORKFLOW-EDIT-16). Embedded, leaving the tab with unsaved edits asks first (-17). */
export function WorkflowEditor({ name, embedded = false }: { name: string; embedded?: boolean }) {
  const { profile } = useProfile();
  const loaded = useQuery({
    queryKey: ["workflow", profile, name],
    enabled: profile !== null,
    retry: false,
    queryFn: async (): Promise<WorkflowDetail | null> => {
      const r = await api.GET("/api/workflows/{name}", {
        params: { path: { name }, query: { profile: profile ?? "" } },
      });
      if (r.response.status === 404) return null; // a new workflow
      return ok(r);
    },
  });
  if (loaded.error) return <Alert color="red">{loaded.error.message}</Alert>;
  if (loaded.data === undefined || profile === null) return <Text c="dimmed">Loading…</Text>;
  return (
    <Editor
      key={`${profile}/${name}`}
      profile={profile}
      name={name}
      file={loaded.data}
      embedded={embedded}
    />
  );
}

function Editor({
  profile,
  name,
  file,
  embedded,
}: {
  profile: string;
  name: string;
  file: WorkflowDetail | null;
  embedded: boolean;
}) {
  const queryClient = useQueryClient();
  const [text, setText] = useState(file?.yaml ?? starter(name));
  const [sha, setSha] = useState<string | null>(file?.sha256 ?? null);
  const [savedText, setSavedText] = useState(file?.yaml ?? null);
  const [conflict, setConflict] = useState(false);
  const [copied, setCopied] = useState(false);
  const [debounced] = useDebouncedValue(text, CHECK_DELAY_MS);
  const dirty = text !== savedText;

  // WORKFLOW-EDIT-8, -9: a newer check replaces an older one; each text has its own key.
  const check = useQuery({
    queryKey: ["workflow-check", profile, name, debounced],
    placeholderData: keepPreviousData,
    retry: false,
    queryFn: async ({ signal }) =>
      ok(
        await api.POST("/api/workflows/check", {
          params: { query: { profile } },
          body: { name, yaml: debounced },
          signal,
        }),
      ),
  });

  const save = useMutation({
    mutationFn: async () =>
      ok(
        await api.PUT("/api/workflows/{name}", {
          params: { path: { name }, query: { profile } },
          body: { yaml: text, sha256: sha },
        }),
      ),
    onSuccess: async (saved) => {
      setSha(saved.sha256);
      setSavedText(text);
      setConflict(false);
      await queryClient.invalidateQueries({ queryKey: ["workflow", profile, name] });
      await queryClient.invalidateQueries({ queryKey: ["workflows", profile] });
      await queryClient.invalidateQueries({ queryKey: ["triggers", profile] });
    },
    onError: (err) => {
      if (err instanceof ApiError && (err.code === "hash_mismatch" || err.code === "exists"))
        setConflict(true);
    },
  });

  const reload = async (): Promise<void> => {
    const fresh = ok(
      await api.GET("/api/workflows/{name}", {
        params: { path: { name }, query: { profile } },
      }),
    );
    setText(fresh.yaml);
    setSha(fresh.sha256);
    setSavedText(fresh.yaml);
    setConflict(false);
    queryClient.setQueryData(["workflow", profile, name], fresh);
  };

  // WORKFLOW-EDIT-12: ask before leaving with unsaved edits, in the app and on reload.
  // As the Edit tab (-17), switching to another tab is leaving too.
  const blocker = useBlocker(
    ({ currentLocation, nextLocation }) =>
      dirty &&
      (currentLocation.pathname !== nextLocation.pathname ||
        (embedded && new URLSearchParams(nextLocation.search).get("tab") !== "edit")),
  );
  useEffect(() => {
    if (!dirty) return;
    const warn = (e: BeforeUnloadEvent): void => {
      e.preventDefault();
    };
    window.addEventListener("beforeunload", warn);
    return () => {
      window.removeEventListener("beforeunload", warn);
    };
  }, [dirty]);

  // The saved file's detail, for the trust panel after a save (WORKFLOW-EDIT-6).
  // Its own key: the loader's entry holds null for a new file (the 404). Invalidating
  // ["workflow", profile, name] still refreshes it (a prefix).
  const detail = useQuery({
    queryKey: ["workflow", profile, name, "saved"],
    enabled: savedText !== null,
    queryFn: async () =>
      ok(
        await api.GET("/api/workflows/{name}", {
          params: { path: { name }, query: { profile } },
        }),
      ),
  });
  const result = check.data;
  const saveError =
    save.error && !(save.error instanceof ApiError && save.error.code === "hash_mismatch")
      ? save.error.message
      : null;

  return (
    <Stack>
      <Group justify={embedded ? "flex-end" : "space-between"}>
        {!embedded && (
          <Title order={2}>
            {file === null && savedText === null ? "New workflow" : "Edit workflow"} {name}
          </Title>
        )}
        <Group gap="xs">
          {result !== undefined && (
            <Badge color={result.valid ? "green" : "red"} variant="light" data-testid="valid">
              {result.valid ? "valid" : "invalid"}
            </Badge>
          )}
          {dirty && (
            <Badge color="yellow" variant="light">
              unsaved
            </Badge>
          )}
          {savedText !== null && !embedded && (
            <Anchor component={Link} to={workflowLink(profile, name, { tab: "details" })}>
              Workflow page
            </Anchor>
          )}
        </Group>
      </Group>
      <YamlEditor
        value={text}
        onChange={setText}
        errors={result?.errors ?? []}
        label={`Workflow ${name}`}
      />
      {conflict && (
        <Alert color="yellow" data-testid="conflict">
          <Stack gap="xs">
            <Text size="sm">
              {save.error instanceof ApiError && save.error.code === "exists"
                ? "A workflow with this name already exists."
                : "The file changed on disk since you opened it."}{" "}
              Your text is still here. Reload to see the file on disk (this drops your edits), or
              copy your text first.
            </Text>
            <Group>
              <Button size="xs" variant="light" onClick={() => void reload()}>
                Reload
              </Button>
              <Button
                size="xs"
                variant="light"
                onClick={() => {
                  void navigator.clipboard.writeText(text).then(() => {
                    setCopied(true);
                  });
                }}
              >
                {copied ? "Copied" : "Copy my text"}
              </Button>
            </Group>
          </Stack>
        </Alert>
      )}
      {saveError !== null && <Alert color="red">{saveError}</Alert>}
      <Group>
        <Button
          onClick={() => {
            save.mutate();
          }}
          loading={save.isPending}
          disabled={!dirty}
          data-testid="save"
        >
          Save
        </Button>
        {savedText !== null && !dirty && (
          <Text size="sm" c="dimmed">
            Saved.
          </Text>
        )}
      </Group>
      {result !== undefined && result.errors.length > 0 && (
        <Stack gap="xs">
          <Title order={4}>Errors</Title>
          <ErrorList errors={result.errors} />
        </Stack>
      )}
      {check.error && <Alert color="red">{check.error.message}</Alert>}
      {result !== undefined && <WorkflowWarnings warnings={result.warnings ?? []} />}
      <Stack gap="xs">
        <Title order={4}>Safety report (as typed)</Title>
        {result !== undefined && <SafetyReport findings={result.safety} />}
      </Stack>
      {!dirty && detail.data !== undefined && !detail.data.trusted && detail.data.valid && (
        <>
          <Alert color="yellow">
            This version isn&apos;t trusted yet. Saving never trusts a workflow: review it and trust
            it below before its shell steps or triggers run.
          </Alert>
          <Review wf={detail.data} profile={profile} />
        </>
      )}
      <Modal
        opened={blocker.state === "blocked"}
        onClose={() => blocker.reset?.()}
        title="Leave without saving?"
      >
        <Stack>
          <Text size="sm">Your edits to {name} aren&apos;t saved.</Text>
          <Group justify="flex-end">
            <Button variant="default" onClick={() => blocker.reset?.()}>
              Stay
            </Button>
            <Button color="red" onClick={() => blocker.proceed?.()}>
              Leave
            </Button>
          </Group>
        </Stack>
      </Modal>
    </Stack>
  );
}
