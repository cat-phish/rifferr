import {
  Alert,
  Anchor,
  Badge,
  Box,
  Button,
  Card,
  Checkbox,
  Group,
  Modal,
  Pagination,
  Stack,
  Switch,
  Table,
  Tabs,
  Text,
  Title,
  Tooltip,
} from "@mantine/core";
import { replaceEqualDeep, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { createContext, useCallback, useContext, useEffect, useMemo, useState } from "react";
import { Link, Navigate, useSearchParams } from "react-router";
import { api, ok } from "../api/client";
import { AlbumCheckView } from "../components/AlbumCheck";
import { CoverPicker } from "../components/CoverPicker";
import { ChoiceGroupCard, groupChoices, type ChoiceGroup } from "../components/ChoiceGroupView";
import { ChoiceReviewView } from "../components/ChoiceReviewView";
import { AlbumLine, TracksSection, WhyLines } from "../components/ReviewContext";
import { CleanupDecisionView } from "../components/CleanupDecisionView";
import { DestinationTree } from "../components/DestinationTree";
import { FileChangeSetView } from "../components/FileChangeSetView";
import { MoveConflictView } from "../components/MoveConflictView";
import { PruneDecisionView } from "../components/PruneDecisionView";
import { ActionsSlotContext, FooterSlotContext, HeaderActions } from "../components/HeaderActions";
import { DecidedContext, ItemIdContext, jobOf } from "../components/Decided";
import { Diff } from "../components/Diff";
import { GATE_TABLE, GateChanges } from "../components/GateChanges";
import { useFold } from "../components/Fold";
import { NoteField } from "../components/NoteField";
import { TokenBadge } from "../components/MatchBadge";
import { tc } from "../theme";
import { ImportDecisionView } from "../components/ImportDecisionView";
import type { ChangeSet, GateAlbum, QueueItem, ReviewGate } from "../api/types";
import { useProfile, withProfile } from "../hooks/useProfile";
import { usePipeline, useReviewQueue, useWorkflowSteps } from "../hooks/useReviewQueue";
import { BULK_ACTIONS, bulkKind, decideAll, type BulkFailure, type BulkKind } from "../lib/bulk";
import { AIRequestPreview, SuggestAllButton, suggestable } from "../components/AISuggestions";
import { useAppEventListener } from "../lib/appEvents";
import { runDuration, sameValue, time } from "../lib/format";
import { fromHeld, toRequest, type Pending } from "../lib/grid";
import { StatusBadge } from "../components/StatusBadge";
import {
  AlbumLocation,
  ImportAgainButton,
  RetryAlbumButton,
  RetryAllButton,
} from "../components/RetryAlbum";
import { BulkUndoMenu, UndoAlbumMenu } from "../components/UndoAlbum";
import {
  count,
  currentOf,
  defaultAccepted,
  FINISHING_STAGE,
  failedByStep,
  type FailedEntry,
  fieldRows,
  formatValue,
  groupByStep,
  laneOf,
  pipelineByStep,
  type PipelineEntry,
  reviewWorkflows,
  stageTabs,
  type ReviewWorkflow,
  reviewLink,
  targetKey,
  type FieldRow,
  type StepSection,
  workflowLink,
} from "../lib/review";

interface Selection {
  selected: Map<string, QueueItem>;
  kind: BulkKind | null;
  toggle: (item: QueueItem) => void;
  /** Select every one of `items`, or clear them when all are selected (REVIEW-QUEUE-21). */
  toggleAll: (items: QueueItem[]) => void;
}

/** Items picked to decide together (F-DASHBOARD DASHBOARD-13). */
const SelectionContext = createContext<Selection>({
  selected: new Map(),
  kind: null,
  toggle: () => undefined,
  toggleAll: () => undefined,
});

interface DecidedEntry {
  /** The item as it was when decided; a change brings it back. */
  item: QueueItem;
  jobId: string | null;
  /** When its job finished (`job.finished`); a refetch after that brings it back. */
  finishedAt: number | null;
}

/** The review queue: ChangeSets, review gates, import and cleanup decisions that wait for a decision, grouped by
 * run (F-REVIEW-QUEUE). Updates come from ``/api/events`` via the app shell. Several items
 * of one kind can be decided together (F-DASHBOARD DASHBOARD-13). */
export function ReviewPage({
  workflow: fixed,
  hub = false,
}: { workflow?: string; hub?: boolean } = {}) {
  const { profile, profilesPending } = useProfile();
  // Inside a workflow's page (`workflow`), on the Workflows hub (`hub`, UI-REFRESH-23), or
  // the old `/review` link, which goes on to the workflow's page.
  const embedded = fixed !== undefined;
  const [params, setParams] = useSearchParams();
  const focus = params.get("item");
  const runFilter = params.get("run");
  // The old `/review` link redirects by the queue, so it must not use a stale one.
  const redirects = !embedded && !hub;
  const queue = useReviewQueue(profile, redirects);
  const items = useMemo(
    () => (queue.data ?? []).filter((i) => runFilter === null || i.run_id === runFilter),
    [queue.data, runFilter],
  );
  const queryClient = useQueryClient();
  const [picked, setPicked] = useState<Map<string, QueueItem>>(new Map());
  const [failures, setFailures] = useState<BulkFailure[]>([]);
  // Items decided elsewhere drop out of the selection.
  const selection = useMemo<Selection>(() => {
    const selected = new Map([...picked].filter(([id]) => items.some((i) => i.id === id)));
    const first = selected.values().next();
    const kind = first.done ? null : bulkKind(first.value);
    return {
      selected,
      kind,
      toggle: (item) => {
        setPicked((old) => {
          const next = new Map(old);
          if (next.has(item.id)) next.delete(item.id);
          else next.set(item.id, item);
          return next;
        });
      },
      toggleAll: (group) => {
        setPicked((old) => {
          const next = new Map(old);
          if (group.every((i) => next.has(i.id))) for (const i of group) next.delete(i.id);
          else for (const i of group) next.set(i.id, i);
          return next;
        });
      },
    };
  }, [picked, items]);
  const { selected, kind } = selection;
  // Items decided here leave the waiting list at once (UI-REFRESH-20). One comes back if
  // it changes (an error, a conflict) or its job finishes while it still waits.
  const [decidedMap, setDecided] = useState<Map<string, DecidedEntry>>(new Map());
  const markDecided = useCallback(
    (itemId: string, jobId?: string | null) => {
      const item = (queue.data ?? []).find((i) => i.id === itemId);
      if (item === undefined) return;
      setDecided((old) =>
        new Map(old).set(itemId, {
          item,
          jobId: jobId ?? null,
          finishedAt: null,
        }),
      );
    },
    [queue.data],
  );
  useAppEventListener((event) => {
    // Only a job that failed brings its item back: after a successful decision job the
    // run still has to carry the decision out (a library move applies when the run
    // resumes), and the item leaves once it has (UI-REFRESH-20).
    if (event.type !== "job.finished" || event.data.state === "succeeded") return;
    const job = event.data.job_id;
    setDecided((old) => {
      let changed = false;
      const next = new Map(old);
      for (const [id, e] of old) {
        if (e.jobId !== null && e.jobId === job && e.finishedAt === null) {
          next.set(id, { ...e, finishedAt: Date.now() });
          changed = true;
        }
      }
      return changed ? next : old;
    });
  });
  const decided = useMemo(() => {
    const byId = new Map(items.map((item) => [item.id, item]));
    return new Set(
      [...decidedMap]
        .filter(([id, e]) => {
          const item = byId.get(id);
          // A refetch can move a card to another position in the response.
          if (item === undefined || replaceEqualDeep(e.item, item) !== e.item) return false;
          return e.finishedAt === null || queue.dataUpdatedAt <= e.finishedAt;
        })
        .map(([id]) => id),
    );
  }, [decidedMap, items, queue.dataUpdatedAt]);
  // One workflow at a time (UI-REFRESH-22): a deep-linked item's, else the URL's, else the
  // first with items. Its stage tabs are permanent: one per step that can wait, with its
  // count (UI-REFRESH-13). A deep-linked item picks its tab; otherwise the URL's `stage`,
  // else the first tab with items. Both go into the URL, so nothing switches on its own.
  const workflowSteps = useWorkflowSteps(profile);
  const workflows = useMemo(
    () => reviewWorkflows(workflowSteps.data ?? [], items, hub),
    [workflowSteps.data, items, hub],
  );
  const stepOrders = useMemo(() => new Map(workflows.map((w) => [w.name, w.steps])), [workflows]);
  // The hub is the overview: every workflow with its stages (UI-REFRESH-22, -23).
  const overview = hub;
  const focusItem = items.find((i) => i.id === focus);
  const urlWorkflow = embedded ? fixed : params.get("workflow");
  const workflowName = embedded
    ? fixed
    : ((focusItem && (focusItem.workflow ?? "")) ??
      urlWorkflow ??
      (workflows.find((w) => w.count > 0) ?? workflows[0])?.name);
  const workflow = workflows.find((w) => w.name === workflowName) ?? {
    name: workflowName ?? "",
    steps: [],
    waits: [],
    count: 0,
  };
  const sections = useMemo(
    () =>
      groupByStep(
        items.filter((i) => (i.workflow ?? "") === workflowName),
        stepOrders,
        decided,
      ),
    [items, stepOrders, workflowName, decided],
  );
  // The Pipeline tab (UI-REFRESH-24): a stage tab per step, with the albums at each step
  // that don't wait on review; waiting items stay first.
  const pipeline = usePipeline(profile, embedded ? workflowName : undefined);
  const shownIds = new Set(
    sections.flatMap((sec) => sec.items.map((i) => i.id)).filter((id) => !decided.has(id)),
  );
  const atStep = pipelineByStep(
    workflow.steps,
    pipeline.data?.lanes ?? [],
    pipeline.data?.starting ?? [],
    shownIds,
  );
  // Failed albums stay at the step they failed at (UI-REFRESH-27).
  const failedAt = failedByStep(workflow.steps, pipeline.data?.failed ?? []);
  const failuresAt = (value: string) => failedAt.get(value) ?? [];
  const tabs = stageTabs(workflow, sections, embedded);
  if (
    embedded &&
    ((atStep.get(FINISHING_STAGE)?.length ?? 0) > 0 ||
      (failedAt.get(FINISHING_STAGE)?.length ?? 0) > 0)
  )
    tabs.push({ value: FINISHING_STAGE, label: "Finishing", section: undefined });
  const albumsAt = (value: string) => atStep.get(value) ?? [];
  const focusTab = tabs.find((t) => t.section?.items.some((i) => i.id === focus));
  const urlStage = params.get("stage");
  const stage =
    focusTab?.value ??
    urlStage ??
    (
      tabs.find((t) => t.section) ??
      tabs.find((t) => albumsAt(t.value).length > 0) ??
      tabs.find((t) => failuresAt(t.value).length > 0) ??
      tabs[0]
    )?.value;
  const stageReady = stage !== undefined && urlStage === stage;
  const waitingTabs = tabs.filter((t) => (t.section?.items.length ?? 0) > 0);
  const shown = tabs.find((t) => t.value === stage)?.section;
  // UNDO-STEP-14: every album of this workflow at the stage, waiting on review or not.
  const shownHere = new Set(shown?.items.map((i) => i.id));
  const stageAlbums = (pipeline.data?.lanes ?? [])
    .filter((l) =>
      l.holds.some((h) => shownIds.has(h.ref))
        ? l.holds.some((h) => shownHere.has(h.ref))
        : l.position === stage,
    )
    .map((l) => ({ run_id: l.run_id, album_id: l.key, label: l.label }));
  useEffect(() => {
    if (
      !embedded ||
      queue.isPending ||
      workflowSteps.isPending ||
      stage === undefined ||
      urlStage === stage
    )
      return;
    setParams(
      (old) => {
        const next = new URLSearchParams(old);
        next.set("stage", stage);
        return next;
      },
      { replace: true },
    );
  }, [embedded, stage, urlStage, setParams, queue.isPending, workflowSteps.isPending]);
  const pickStage = (value: string | null) => {
    if (value === null) return;
    setPicked(new Map());
    setParams((old) => {
      const next = new URLSearchParams(old);
      next.set("stage", value);
      next.delete("item");
      return next;
    });
  };
  const bulk = useMutation({
    mutationFn: async (action: string) => decideAll([...selected.values()], action),
    onSuccess: (failed) => {
      setFailures(failed);
      setPicked(new Map());
    },
    onSettled: () => void queryClient.invalidateQueries({ queryKey: ["review"] }),
  });

  const focusShown = focus !== null && items.some((i) => i.id === focus);

  if (redirects) {
    // The old `/review` page (notifications, run pages): on to the item's or run's
    // workflow once the queue is known; with nothing to pick, to the hub (UI-REFRESH-23).
    if (profilesPending || queue.data === undefined || queue.isFetching || workflowSteps.isPending)
      return null;
    const pickedName =
      focus !== null ||
      runFilter !== null ||
      params.get("workflow") !== null ||
      workflows.length === 1
        ? workflowName
        : undefined;
    if (pickedName === undefined)
      return <Navigate replace to={withProfile("/workflows", profile)} />;
    return (
      <Navigate
        replace
        to={workflowLink(profile, pickedName, {
          stage: params.get("stage"),
          item: focus,
          run: runFilter,
        })}
      />
    );
  }
  if (overview)
    return (
      <ReviewOverview
        workflows={workflows}
        items={items}
        stepOrders={stepOrders}
        loaded={queue.data !== undefined}
        error={queue.error?.message ?? null}
      />
    );

  return (
    <Stack>
      {runFilter !== null && (
        <Group justify="flex-end">
          <Anchor component={Link} to={workflowLink(profile, workflowName ?? "")}>
            Show every run
          </Anchor>
        </Group>
      )}
      {queue.error && <Alert color="red">{queue.error.message}</Alert>}
      {suggestable(items).length > 0 && (
        <Group justify="flex-end" data-testid="ai-bulk">
          <SuggestAllButton items={items} />
        </Group>
      )}
      {kind !== null && (
        <Card withBorder padding="xs" data-testid="bulk-bar">
          <Group justify="space-between">
            <Text size="sm">{count(selected.size, "item")} selected</Text>
            <Group gap="xs">
              {BULK_ACTIONS[kind].map((a) => (
                <Button
                  key={a.value}
                  size="xs"
                  color={a.danger ? "red" : undefined}
                  variant={a.danger ? "light" : "filled"}
                  loading={bulk.isPending && bulk.variables === a.value}
                  disabled={bulk.isPending}
                  onClick={() => {
                    bulk.mutate(a.value);
                  }}
                >
                  {a.label} selected
                </Button>
              ))}
              <Button
                size="xs"
                variant="default"
                disabled={bulk.isPending}
                onClick={() => {
                  setPicked(new Map());
                }}
              >
                Clear
              </Button>
            </Group>
          </Group>
        </Card>
      )}
      {failures.length > 0 && (
        <Alert
          color="red"
          data-testid="bulk-failures"
          withCloseButton
          onClose={() => {
            setFailures([]);
          }}
        >
          {count(failures.length, "item")} could not be decided:
          {failures.map((f) => (
            <Text key={f.id} size="sm">
              {f.id}: {f.message}
            </Text>
          ))}
        </Alert>
      )}
      {queue.data !== undefined && items.length === 0 && (
        <Text c="dimmed" data-testid="queue-empty">
          Nothing waits for review.
        </Text>
      )}
      {focus !== null && queue.data !== undefined && !focusShown && (
        <Alert color="gray" data-testid="focus-gone">
          That item no longer waits for review.
        </Alert>
      )}
      {embedded && stageReady && waitingTabs.length > 0 && (
        <Card withBorder padding="xs" data-testid="waiting-bar">
          <Group gap="xs">
            <Text size="sm" fw={600}>
              Waiting for review
            </Text>
            {waitingTabs.map((t) => (
              <Button
                key={t.value}
                size="compact-xs"
                variant={t.value === stage ? "filled" : "light"}
                data-testid="waiting-chip"
                onClick={() => {
                  pickStage(t.value);
                }}
              >
                {t.label} · {String(t.section?.items.length ?? 0)}
              </Button>
            ))}
          </Group>
        </Card>
      )}
      <SelectionContext.Provider value={selection}>
        <DecidedContext.Provider value={markDecided}>
          {stageReady && (tabs.length > 0 || items.length > 0) && (
            <Tabs value={stage} onChange={pickStage} keepMounted={false}>
              <Tabs.List data-testid="stage-tabs">
                {tabs.map((t) => (
                  <StageTabButton
                    key={t.value}
                    value={t.value}
                    label={t.label}
                    n={t.section?.items.length ?? 0}
                    albums={embedded ? albumsAt(t.value).length : undefined}
                    failed={embedded ? failuresAt(t.value).length : undefined}
                  />
                ))}
                {!tabs.some((t) => t.value === stage) && (
                  <StageTabButton value={stage} label={stage} n={0} />
                )}
              </Tabs.List>
              <Box pt="sm">
                {embedded && stageAlbums.length > 0 && (
                  <Group justify="flex-end" mb={4} data-testid="stage-undo">
                    <BulkUndoMenu
                      button={`Send all ${String(stageAlbums.length)} back…`}
                      albums={stageAlbums}
                    />
                  </Group>
                )}
                {shown ? (
                  <StepSectionCard
                    key={JSON.stringify([profile, shown.key])}
                    section={shown}
                    focus={focus}
                  />
                ) : (
                  <Text c="dimmed" data-testid="stage-empty">
                    Nothing waiting at this step.
                  </Text>
                )}
                {embedded && failuresAt(stage).length > 0 && (
                  <FailedHere entries={failuresAt(stage)} workflow={fixed} step={stage} />
                )}
                {embedded && albumsAt(stage).length > 0 && <AtThisStep entries={albumsAt(stage)} />}
              </Box>
            </Tabs>
          )}
        </DecidedContext.Provider>
      </SelectionContext.Provider>
    </Stack>
  );
}

/** A proposed ChangeSet that moves (or copies) an album's files, or only queues a
 * library rename for an album already in place (S-LIBRARY-MOVE, LIBRARY-MOVE-20a). */
function isFileMove(item: QueueItem): boolean {
  return (
    (item.changeset?.files?.length ?? 0) > 0 || (item.changeset?.variant_renames?.length ?? 0) > 0
  );
}

/** Every workflow that can wait for review, with its stages and counts (UI-REFRESH-22). */
function ReviewOverview({
  workflows,
  items,
  stepOrders,
  loaded,
  error,
}: {
  workflows: readonly ReviewWorkflow[];
  items: readonly QueueItem[];
  stepOrders: ReadonlyMap<string, readonly string[]>;
  loaded: boolean;
  error: string | null;
}) {
  const { profile } = useProfile();
  const link = (name: string, stage?: string) => workflowLink(profile, name, { stage });
  return (
    <Stack>
      <Group justify="space-between">
        <Title order={2}>Workflows</Title>
        <Button
          component={Link}
          to={withProfile("/workflow-files", profile)}
          variant="light"
          size="xs"
          data-testid="edit-workflows"
        >
          Edit workflows
        </Button>
      </Group>
      {error !== null && <Alert color="red">{error}</Alert>}
      {loaded && workflows.length === 0 && (
        <Text c="dimmed" data-testid="queue-empty">
          Nothing waits for review.
        </Text>
      )}
      {workflows.map((w) => {
        const mine = items.filter((i) => (i.workflow ?? "") === w.name);
        const tabs = stageTabs(w, groupByStep(mine, stepOrders));
        const oldest = mine.map((i) => i.created_at).sort()[0];
        return (
          <Card key={w.name} withBorder padding="sm" data-testid="review-workflow-card">
            <Group justify="space-between" align="baseline">
              <Group gap="xs" align="baseline">
                <Anchor component={Link} to={link(w.name)} fw={600}>
                  {w.name || "Other"}
                </Anchor>
                <Text size="sm" c="dimmed" data-testid="workflow-waiting">
                  {w.count === 0 ? "nothing waiting" : `${count(w.count, "item")} waiting`}
                  {oldest !== undefined && ` · oldest ${time(oldest)}`}
                </Text>
              </Group>
            </Group>
            <Group gap="xs" mt={6} wrap="wrap">
              {tabs.map((t) => {
                const n = t.section?.items.length ?? 0;
                return (
                  <Anchor
                    key={t.value}
                    component={Link}
                    to={link(w.name, t.value)}
                    size="sm"
                    c={n === 0 ? "dimmed" : undefined}
                    data-testid="overview-stage"
                  >
                    {t.label}{" "}
                    <Badge size="sm" variant="light" color={n === 0 ? "gray" : undefined}>
                      {String(n)}
                    </Badge>
                  </Anchor>
                );
              })}
            </Group>
          </Card>
        );
      })}
    </Stack>
  );
}

/** One stage tab with its count; dimmed while nothing waits there (UI-REFRESH-13). With
 * `albums`, also the count of albums at that step not waiting on review (UI-REFRESH-24);
 * with `failed`, a red count of albums that failed there (UI-REFRESH-27). */
function StageTabButton({
  value,
  label,
  n,
  albums,
  failed,
}: {
  value: string;
  label: string;
  n: number;
  albums?: number;
  failed?: number;
}) {
  return (
    <Tabs.Tab
      value={value}
      data-testid="stage-tab"
      c={n === 0 && !albums && !failed ? "dimmed" : undefined}
      rightSection={
        <Group gap={4} wrap="nowrap">
          <Badge
            size="sm"
            variant="light"
            color={n === 0 ? "gray" : undefined}
            data-testid="stage-count"
          >
            {String(n)}
          </Badge>
          {albums !== undefined && albums > 0 && (
            <Text size="xs" c="dimmed" data-testid="stage-albums" title="Albums at this step">
              +{String(albums)}
            </Text>
          )}
          {failed !== undefined && failed > 0 && (
            <Badge
              size="sm"
              color="red"
              variant="filled"
              data-testid="stage-failed"
              title="Albums that failed at this step"
            >
              {String(failed)} failed
            </Badge>
          )}
        </Group>
      }
    >
      {label}
    </Tabs.Tab>
  );
}

/** The albums that failed at a step, with the error and their run (UI-REFRESH-27). */
function FailedHere({
  entries,
  workflow,
  step,
}: {
  entries: readonly FailedEntry[];
  workflow: string | undefined;
  step: string;
}) {
  const { profile } = useProfile();
  const retryable = entries.filter((e) => e.retryable && e.step === step);
  return (
    <Stack gap="xs" mt="md" data-testid="failed-here">
      <Group justify="space-between">
        <Text size="sm" fw={600} c="red">
          Failed here
        </Text>
        {workflow && retryable.length >= 2 && (
          <RetryAllButton workflow={workflow} step={step} labels={retryable.map((e) => e.label)} />
        )}
      </Group>
      <Table>
        <Table.Tbody>
          {entries.map((e) => (
            <Table.Tr key={e.key} data-testid="failed-album">
              <Table.Td>{e.label}</Table.Td>
              <Table.Td>
                <Text size="sm" c="red" data-testid="failed-error">
                  {e.error ?? "failed"}
                </Text>
              </Table.Td>
              <Table.Td>
                <Text size="xs" c="dimmed" title={e.failedAt}>
                  {runDuration(e.failedAt)} ago
                </Text>
              </Table.Td>
              <Table.Td>
                {e.importInput ? (
                  <Text size="xs" c="dimmed" ff="monospace" data-testid="failed-location">
                    {e.importInput}
                  </Text>
                ) : (
                  <AlbumLocation album={e.album} />
                )}
              </Table.Td>
              <Table.Td>
                <Anchor component={Link} to={withProfile(`/runs/${e.runId}`, profile)} size="sm">
                  Run
                </Anchor>
              </Table.Td>
              <Table.Td>
                {e.retryable && e.step && (
                  <RetryAlbumButton runId={e.runId} album={e.album} label={e.label} step={e.step} />
                )}
                {!e.retryable && e.importInput && workflow && (
                  <ImportAgainButton workflow={workflow} input={e.importInput} />
                )}
              </Table.Td>
            </Table.Tr>
          ))}
        </Table.Tbody>
      </Table>
    </Stack>
  );
}

/** The albums at a step that don't wait on review (UI-REFRESH-24); read-only. */
function AtThisStep({ entries }: { entries: readonly PipelineEntry[] }) {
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

/** "Select all N" for a step's items that can be decided together (REVIEW-QUEUE-21): shown
 * when at least two of them share a bulk kind the current selection allows. */
function SelectAll({ items }: { items: QueueItem[] }) {
  const selection = useContext(SelectionContext);
  const first = items.map(bulkKind).find((k) => k !== null) ?? null;
  const group = items.filter((i) => bulkKind(i) === first);
  if (first === null || group.length < 2) return null;
  const all = group.every((i) => selection.selected.has(i.id));
  const some = group.some((i) => selection.selected.has(i.id));
  return (
    <Checkbox
      size="xs"
      label={`Select all ${String(group.length)}`}
      data-testid="select-all"
      checked={all}
      indeterminate={some && !all}
      disabled={selection.kind !== null && selection.kind !== first}
      onChange={() => {
        selection.toggleAll(group);
      }}
    />
  );
}

/** One workflow step's waiting items, oldest first (REVIEW-QUEUE-11, UI-REFRESH-13). */
/** "Group by <field>" for a choice step's tab (F-CHOICE-GROUPS CHOICE-GROUPS-2): kept in
 * the URL (`?group=1`) and remembered per step in this browser. Without either, the step's
 * `group_default` decides (F-CHOICE-MEMORY CHOICE-MEMORY-9). */
function useGroupSwitch(
  stepId: string | null,
  byDefault: boolean,
): [boolean, (on: boolean) => void] {
  const [params, setParams] = useSearchParams();
  const key = `rifferr.review.group.${stepId ?? ""}`;
  const [on, setOn] = useState(() => {
    const raw = params.get("group");
    if (raw !== null) return raw === "1";
    try {
      const saved = localStorage.getItem(key);
      return saved === null ? byDefault : saved === "1";
    } catch {
      return byDefault;
    }
  });
  const set = (next: boolean) => {
    setOn(next);
    try {
      localStorage.setItem(key, next ? "1" : "0");
    } catch {
      // storage blocked: the switch lasts until reload
    }
    setParams(
      (old) => {
        const p = new URLSearchParams(old);
        p.set("group", next ? "1" : "0");
        return p;
      },
      { replace: true },
    );
  };
  return [on, set];
}

const REVIEW_PAGE_SIZE = 15;

function scrollToReviewItem(id: string) {
  const item = [...document.querySelectorAll<HTMLElement>("[data-item]")].find(
    (element) => element.dataset.item === id,
  );
  // jsdom has no scrollIntoView.
  // eslint-disable-next-line @typescript-eslint/no-unnecessary-condition
  item?.scrollIntoView?.({ block: "center" });
}

function StepSectionCard({ section, focus }: { section: StepSection; focus: string | null }) {
  const queryClient = useQueryClient();
  const [, setParams] = useSearchParams();
  const choices = section.items.filter((i) => i.kind === "choice" && i.choice_review);
  const groupField = choices[0]?.choice_review?.group_by ?? null;
  const canGroup = choices.length >= 2 && groupField !== null;
  const [grouped, setGrouped] = useGroupSwitch(
    section.stepId ?? null,
    choices.some((i) => i.choice_review?.group_default),
  );
  const grouping = canGroup && grouped;
  const cards: (ChoiceGroup | QueueItem)[] = grouping
    ? [
        ...groupChoices(choices.filter((i) => i.id !== focus)),
        ...section.items.filter((i) => i.id === focus || !(i.kind === "choice" && i.choice_review)),
      ]
    : section.items;
  const [page, setPage] = useState(1);
  const lastPage = Math.ceil(cards.length / REVIEW_PAGE_SIZE);
  const focusedIndex = cards.findIndex((card) => !("items" in card) && card.id === focus);
  const shownPage =
    focusedIndex >= 0 ? Math.floor(focusedIndex / REVIEW_PAGE_SIZE) + 1 : Math.min(page, lastPage);
  const pageStart = (shownPage - 1) * REVIEW_PAGE_SIZE;
  // Scroll after the page containing the linked card has mounted (REVIEW-QUEUE-16).
  useEffect(() => {
    if (focus !== null && focusedIndex >= 0) scrollToReviewItem(focus);
  }, [focus, focusedIndex]);
  const [groupFailures, setGroupFailures] = useState<{ label: string; reason: string }[]>([]);
  const [confirm, setConfirm] = useState<"accept" | "reject" | null>(null);
  const proposed = useMemo(
    () => section.items.filter((i) => i.kind === "changeset" && i.state === "proposed"),
    [section.items],
  );
  // LIBRARY-MOVE-20: bulk Move/Copy all skips albums carrying a pending library rename.
  const bulkAcceptable = proposed.filter((i) => (i.changeset?.variant_renames?.length ?? 0) === 0);
  const skippedRenames = proposed.length - bulkAcceptable.length;
  // A stage of library moves reads "Move all N" (UI-REFRESH-21).
  const moves = proposed.length > 0 && proposed.every(isFileMove);
  const treeEntries = useMemo(
    () =>
      proposed
        .filter(isFileMove)
        .map((item) => ({ itemId: item.id, files: item.changeset?.files ?? [] })),
    [proposed],
  );
  const [treeOpen, setTreeOpen] = useState(false);
  const treeFileCount = treeEntries.reduce((sum, entry) => sum + entry.files.length, 0);
  const jumpToItem = (itemId: string) => {
    if (itemId === focus) {
      scrollToReviewItem(itemId);
      return;
    }
    setParams(
      (old) => {
        const next = new URLSearchParams(old);
        next.set("item", itemId);
        return next;
      },
      { replace: true },
    );
  };
  const copies = moves && proposed.some((i) => i.changeset?.files?.some((f) => f.mode === "copy"));
  const acceptVerb = moves ? (copies ? "Copy" : "Move") : "Accept";
  const what = moves ? "album" : "ChangeSet";
  const [failures, setFailures] = useState<BulkFailure[]>([]);
  const bulk = useMutation({
    mutationFn: async (decision: "accept" | "reject") =>
      decideAll(decision === "accept" ? bulkAcceptable : proposed, decision),
    onSuccess: (failed) => {
      setFailures(failed);
    },
    onSettled: () => {
      setConfirm(null);
      void queryClient.invalidateQueries({ queryKey: ["review"] });
    },
  });
  return (
    <Card withBorder data-testid="step-section" data-step={section.stepId ?? ""}>
      <Stack gap="sm">
        <Group justify="space-between">
          <Group gap="xs">
            <Text fw={600} data-testid="step-label">
              {section.label}
            </Text>
            <Text size="xs" c="dimmed" data-testid="step-count">
              {count(section.items.length, "item")}
            </Text>
            <SelectAll items={section.items} />
            {canGroup && (
              <Switch
                size="xs"
                data-testid="group-switch"
                label={`Group by ${groupField}`}
                checked={grouped}
                onChange={(e) => {
                  setGrouped(e.currentTarget.checked);
                }}
              />
            )}
          </Group>
          {proposed.length > 0 && (
            <Group gap="xs">
              <Button
                size="xs"
                variant="light"
                disabled={bulkAcceptable.length === 0}
                onClick={() => {
                  setConfirm("accept");
                }}
              >
                {moves
                  ? skippedRenames > 0
                    ? `${acceptVerb} all ${String(bulkAcceptable.length)} (${String(skippedRenames)} rename library)`
                    : `${acceptVerb} all ${String(bulkAcceptable.length)}`
                  : "Accept all"}
              </Button>
              <Button
                size="xs"
                variant="light"
                color="red"
                onClick={() => {
                  setConfirm("reject");
                }}
              >
                Reject all
              </Button>
            </Group>
          )}
        </Group>
        {bulk.error && <Alert color="red">{bulk.error.message}</Alert>}
        {treeEntries.length > 0 && (
          <Card withBorder padding="xs" data-testid="combined-tree-panel">
            <Stack gap="xs">
              <Group justify="space-between">
                <Button
                  variant="subtle"
                  size="compact-xs"
                  aria-expanded={treeOpen}
                  data-testid="combined-tree-toggle"
                  onClick={() => {
                    setTreeOpen((o) => !o);
                  }}
                >
                  {treeOpen ? "▾" : "▸"} Destination file tree ·{" "}
                  {count(treeEntries.length, "album")} · {count(treeFileCount, "file")}
                </Button>
              </Group>
              {treeOpen && (
                <DestinationTree entries={treeEntries} cycleLevels onJump={jumpToItem} />
              )}
            </Stack>
          </Card>
        )}
        {failures.length > 0 && (
          <Alert color="red" data-testid="section-failures">
            {count(failures.length, "item")} could not be decided.
          </Alert>
        )}
        {groupFailures.length > 0 && (
          <Alert
            color="red"
            data-testid="group-failures"
            withCloseButton
            onClose={() => {
              setGroupFailures([]);
            }}
          >
            {count(groupFailures.length, "album")} could not be decided:{" "}
            {groupFailures.map((f) => `${f.label} (${f.reason})`).join("; ")}
          </Alert>
        )}
        {cards.slice(pageStart, pageStart + REVIEW_PAGE_SIZE).map((card) => {
          if (!("items" in card)) return <QueueItemCard key={card.id} item={card} focus={focus} />;
          const only = card.items[0];
          if (card.items.length === 1 && only !== undefined)
            return <QueueItemCard key={only.id} item={only} focus={focus} />;
          if (groupField === null) return null;
          return (
            <ChoiceGroupCard
              key={`group:${card.value ?? ""}`}
              field={groupField}
              group={card}
              onFailures={setGroupFailures}
              onOpen={(id) => {
                setGrouped(false);
                setParams(
                  (p) => {
                    const next = new URLSearchParams(p);
                    next.set("group", "0");
                    next.set("item", id);
                    return next;
                  },
                  { replace: true },
                );
              }}
            />
          );
        })}
        {lastPage > 1 && (
          <nav aria-label="Review pages">
            <Pagination
              size="sm"
              total={lastPage}
              value={shownPage}
              onChange={(nextPage) => {
                setPage(nextPage);
                if (focus === null) return;
                setParams(
                  (old) => {
                    const next = new URLSearchParams(old);
                    next.delete("item");
                    return next;
                  },
                  { replace: true },
                );
              }}
            />
          </nav>
        )}
      </Stack>
      <Modal
        opened={confirm !== null}
        onClose={() => {
          setConfirm(null);
        }}
        title={confirm === "accept" ? `${acceptVerb} all` : "Reject all"}
      >
        <Stack>
          <Text data-testid="bulk-confirm">
            {confirm === "accept" ? acceptVerb : "Reject"}{" "}
            {count(confirm === "accept" ? bulkAcceptable.length : proposed.length, what)} of{" "}
            {section.label}?{" "}
            {confirm === "accept" && skippedRenames > 0
              ? `${count(skippedRenames, "album")} carrying a library rename ${skippedRenames === 1 ? "is" : "are"} skipped and must be confirmed individually. `
              : ""}
            {moves ? "Albums with a conflict" : "Conflicted ChangeSets"} are left alone.
          </Text>
          <Group justify="flex-end">
            <Button
              variant="default"
              onClick={() => {
                setConfirm(null);
              }}
            >
              Cancel
            </Button>
            <Button
              color={confirm === "reject" ? "red" : undefined}
              loading={bulk.isPending}
              onClick={() => {
                if (confirm !== null) bulk.mutate(confirm);
              }}
            >
              {confirm === "accept" ? acceptVerb : "Reject"}{" "}
              {String(confirm === "accept" ? bulkAcceptable.length : proposed.length)}
            </Button>
          </Group>
        </Stack>
      </Modal>
    </Card>
  );
}

/** The item's album (its lane label) and a link to its run (REVIEW-QUEUE-11). */
function AlbumLabel({ item }: { item: QueueItem }) {
  const { profile } = useProfile();
  const run = useQuery({
    queryKey: ["run", item.run_id],
    retry: false,
    queryFn: async () =>
      ok(await api.GET("/api/runs/{run_id}", { params: { path: { run_id: item.run_id } } })),
  });
  const lane = run.data ? laneOf(item, run.data.lanes ?? []) : null;
  return (
    <Group gap={6} wrap="nowrap">
      {lane !== null && (
        <Text size="sm" fw={500} data-testid="item-album">
          {lane.label}
        </Text>
      )}
      <Anchor
        component={Link}
        to={withProfile(`/runs/${item.run_id}`, profile)}
        size="xs"
        c="dimmed"
        data-testid="item-run"
      >
        run
      </Anchor>
      {lane !== null && item.kind !== "import" && (
        <UndoAlbumMenu runId={item.run_id} album={lane.key} label={lane.label} />
      )}
    </Group>
  );
}

/** The card for one queue item, by kind. */
function QueueItemCard({ item, focus }: { item: QueueItem; focus: string | null }) {
  return item.kind === "bulk" && item.bulk ? (
    <BulkReviewCard key={item.id} item={item} bulk={item.bulk} focused={focus === item.id} />
  ) : item.kind === "gate" && item.gate ? (
    <GateCard key={item.id} item={item} gate={item.gate} focused={focus === item.id} />
  ) : item.kind === "import" && item.import_decision ? (
    <ItemCard
      key={item.id}
      item={item}
      focused={focus === item.id}
      title={
        <Group gap="xs">
          <Text fw={500}>
            {item.import_decision.kind === "duplicate" ? "Duplicate album" : "Import decision"}
          </Text>
          <Text size="sm" c="dimmed">
            step {item.step_id}
          </Text>
        </Group>
      }
    >
      <ImportDecisionView decision={item.import_decision} />
    </ItemCard>
  ) : item.kind === "prune" && item.prune_decision ? (
    <ItemCard
      key={item.id}
      item={item}
      focused={focus === item.id}
      title={
        <Group gap="xs">
          <Text fw={500}>Library entries without files</Text>
          <Text size="sm" c="dimmed">
            step {item.step_id}
          </Text>
        </Group>
      }
    >
      <PruneDecisionView decision={item.prune_decision} />
    </ItemCard>
  ) : item.kind === "cleanup" && item.cleanup_decision ? (
    <ItemCard
      key={item.id}
      item={item}
      focused={focus === item.id}
      title={
        <Group gap="xs">
          <Text fw={500}>Folder cleanup</Text>
          <Text size="sm" c="dimmed">
            step {item.step_id}
          </Text>
        </Group>
      }
    >
      <CleanupDecisionView decision={item.cleanup_decision} />
    </ItemCard>
  ) : item.kind === "move" && item.move_conflict ? (
    <ItemCard
      key={item.id}
      item={item}
      focused={focus === item.id}
      title={
        <Group gap="xs">
          <Text fw={500}>Move conflict</Text>
          <Text size="sm" c="dimmed">
            step {item.step_id}
          </Text>
        </Group>
      }
    >
      <MoveConflictView conflict={item.move_conflict} />
    </ItemCard>
  ) : item.kind === "choice" && item.choice_review ? (
    <ItemCard
      key={item.id}
      item={item}
      focused={focus === item.id}
      title={
        <Group gap="xs">
          <Text fw={500}>Choice</Text>
          <Text size="sm" c="dimmed">
            step {item.step_id}
          </Text>
        </Group>
      }
    >
      <ChoiceReviewView review={item.choice_review} />
    </ItemCard>
  ) : item.kind === "cover" && item.cover_review ? (
    <ItemCard
      key={item.id}
      item={item}
      focused={focus === item.id}
      title={
        <Group gap="xs">
          <Text fw={500}>Cover choice</Text>
          <Text size="sm" c="dimmed">
            step {item.step_id}
          </Text>
        </Group>
      }
    >
      <CoverPicker
        profile={item.cover_review.profile}
        mode={{ kind: "review", review: item.cover_review }}
      />
    </ItemCard>
  ) : item.kind === "changeset" &&
    item.changeset &&
    isFileMove(item) &&
    item.state === "proposed" ? (
    <ItemCard
      key={item.id}
      item={item}
      focused={focus === item.id}
      title={
        <Group gap="xs">
          <Text fw={500}>{carriesChanges(item.changeset) ? "ChangeSet" : "Library move"}</Text>
          <Text size="sm" c="dimmed">
            from step {item.step_id}
          </Text>
        </Group>
      }
    >
      {carriesChanges(item.changeset) && item.changeset.rationale && (
        <Text size="sm" data-testid="file-changeset-rationale">
          {item.changeset.rationale}
        </Text>
      )}
      <FileChangeSetView
        id={item.id}
        changeset={item.changeset}
        back={
          item.back_to && item.back_album
            ? { runId: item.run_id, album: item.back_album, to: item.back_to }
            : null
        }
      />
    </ItemCard>
  ) : (
    <ChangeSetCard key={item.id} item={item} focused={focus === item.id} />
  );
}

/** Taller than this, a queue item repeats its actions at its bottom (REVIEW-QUEUE-20). */
const TALL_ITEM_PX = 600;

function ItemCard({
  item,
  focused,
  title,
  children,
}: {
  item: QueueItem;
  focused: boolean;
  title: React.ReactNode;
  children: React.ReactNode;
}) {
  const selection = useContext(SelectionContext);
  const kind = bulkKind(item);
  const [slot, setSlot] = useState<HTMLDivElement | null>(null);
  const [footer, setFooter] = useState<HTMLDivElement | null>(null);
  // A tall item repeats its actions at the bottom (REVIEW-QUEUE-20).
  const [card, setCard] = useState<HTMLDivElement | null>(null);
  const [tall, setTall] = useState(false);
  useEffect(() => {
    if (card === null || typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(([entry]) => {
      if (entry)
        setTall((entry.borderBoxSize[0]?.blockSize ?? entry.contentRect.height) > TALL_ITEM_PX);
    });
    observer.observe(card, { box: "border-box" });
    return () => {
      observer.disconnect();
    };
  }, [card]);
  return (
    <Card
      ref={setCard}
      withBorder
      padding="xs"
      data-testid="queue-item"
      data-item={item.id}
      data-kind={item.kind}
      data-focused={focused ? "true" : undefined}
      style={focused ? { borderColor: "var(--mantine-color-blue-filled)", borderWidth: 2 } : {}}
    >
      <Stack gap={6}>
        {/* One header row: select, kind, age, then the item's actions on the right (UI-REFRESH-10). */}
        <Group justify="space-between" wrap="wrap" gap="xs">
          <Group gap="xs" wrap="nowrap">
            {kind !== null && (
              <Tooltip
                label={
                  selection.kind !== null && selection.kind !== kind
                    ? "Only items of the same kind can be selected together"
                    : "Select for a bulk action: decide several of this kind at once"
                }
              >
                <Checkbox
                  aria-label="Select for bulk action"
                  data-testid="select-item"
                  checked={selection.selected.has(item.id)}
                  disabled={selection.kind !== null && selection.kind !== kind}
                  onChange={() => {
                    selection.toggle(item);
                  }}
                />
              </Tooltip>
            )}
            {title}
            <AlbumLabel item={item} />
            <Text size="xs" c="dimmed">
              {time(item.created_at)}
            </Text>
          </Group>
          <div ref={setSlot} data-testid="item-actions" style={{ marginLeft: "auto" }} />
        </Group>
        <ItemIdContext.Provider value={item.id}>
          <ActionsSlotContext.Provider value={slot}>
            <FooterSlotContext.Provider value={tall ? footer : null}>
              {children}
            </FooterSlotContext.Provider>
          </ActionsSlotContext.Provider>
        </ItemIdContext.Provider>
        {tall && (
          <div
            ref={setFooter}
            data-testid="item-actions-bottom"
            style={{
              borderTop: "1px solid var(--mantine-color-default-border)",
              paddingTop: 6,
            }}
          />
        )}
      </Stack>
    </Card>
  );
}

// -- ChangeSets (REVIEW-QUEUE-12) ----------------------------------------------------------

function ChangeSetCard({ item, focused }: { item: QueueItem; focused: boolean }) {
  const cs = item.changeset;
  const queryClient = useQueryClient();
  const rows = cs ? fieldRows(cs) : [];
  const fold = useFold(rows);
  const markItem = useContext(DecidedContext);
  const markDecided = (jobId?: string | null) => {
    markItem(item.id, jobId);
  };
  const [checked, setChecked] = useState<Set<number>>(() => defaultAccepted(rows));
  const [note, setNote] = useState("");
  const [sent, setSent] = useState<string | null>(null);
  const current = useQuery({
    queryKey: ["changeset-current", item.id],
    retry: false,
    queryFn: async () =>
      ok(
        await api.GET("/api/changesets/{changeset_id}/current", {
          params: { path: { changeset_id: item.id } },
        }),
      ),
  });
  const decide = useMutation({
    mutationFn: async (body: { decision: "accept" | "reject"; accepted?: number[] }) =>
      ok(
        await api.POST("/api/changesets/{changeset_id}/decision", {
          params: { path: { changeset_id: item.id } },
          body: { ...body, note: note.trim() === "" ? null : note.trim() },
        }),
      ),
    onSuccess: (d, body) => {
      markDecided(jobOf(d));
      setSent(body.decision === "accept" ? "Accepting…" : "Rejecting…");
      void queryClient.invalidateQueries({ queryKey: ["review"] });
    },
  });
  const repropose = useMutation({
    mutationFn: async () =>
      ok(
        await api.POST("/api/changesets/{changeset_id}/repropose", {
          params: { path: { changeset_id: item.id } },
        }),
      ),
    onSuccess: (d) => {
      markDecided(jobOf(d));
      setSent("Proposing again on the current values…");
      void queryClient.invalidateQueries({ queryKey: ["review"] });
    },
  });
  const back = useMutation({
    mutationFn: async () =>
      ok(
        await api.POST("/api/runs/{run_id}/lanes/{album_id}/back", {
          params: { path: { run_id: item.run_id, album_id: item.back_album ?? "" } },
          body: { to_step: item.back_to ?? "" },
        }),
      ),
    onSuccess: () => {
      markDecided();
      setSent(`Sent back to ${item.back_to ?? ""}…`);
      void queryClient.invalidateQueries({ queryKey: ["review"] });
    },
  });
  if (!cs) return null;
  const conflicted = item.state === "conflicted";
  // B-121: a move that failed is no field conflict; proposing it again would drop the move.
  const failedMove = conflicted && isFileMove(item);
  const targets = current.data?.targets;
  const labelOf = (row: FieldRow) =>
    targets?.find((t) => targetKey(t.target) === targetKey(row.target))?.label ??
    `${row.target.scope} ${row.target.id}`;
  const missing = new Set(targets?.filter((t) => t.missing).map((t) => targetKey(t.target)));
  const busy = decide.isPending || repropose.isPending || back.isPending || sent !== null;
  const error = decide.error ?? repropose.error ?? back.error;
  const allChecked = checked.size === rows.length;

  return (
    <ItemCard
      item={item}
      focused={focused}
      title={
        <Group gap="xs">
          <Text fw={500}>ChangeSet</Text>
          {item.step_id && (
            <Text size="sm" c="dimmed">
              from step {item.step_id}
            </Text>
          )}
          <TokenBadge token={conflicted ? "warning" : null}>{item.state}</TokenBadge>
        </Group>
      }
    >
      {cs.rationale && <Text size="sm">{cs.rationale}</Text>}
      <WhyLines why={cs.why ?? []} kinds={current.data?.kinds} />
      <AlbumLine shown={current.data?.show} kinds={current.data?.kinds} />
      {cs.targets.some((t) => t.target.scope === "album") && (
        <TracksSection changesetId={item.id} kinds={current.data?.kinds} />
      )}
      {cs.ai_input && <SentToAI changeset={cs} />}
      {conflicted && (
        <Text size="sm" style={{ color: tc("warning") }} data-testid="conflict-note">
          {failedMove
            ? "⚠ This move failed before any file moved, and its album's lane failed. Reject it, fix" +
              " the cause (see the run log), then retry the album from this step."
            : "⚠ This ChangeSet conflicted: a field changed after the step proposed it. Propose it" +
              " again on the current values, or reject it."}
        </Text>
      )}
      {current.error && (
        <Text size="xs" c="dimmed">
          Current values unavailable: {current.error.message}
        </Text>
      )}
      <Table data-testid="field-changes" withRowBorders={false} fz="sm" verticalSpacing={2}>
        <Table.Thead>
          <Table.Tr>
            {!conflicted && (
              <Table.Th w={32}>
                <Checkbox
                  aria-label="Select all"
                  checked={allChecked}
                  indeterminate={checked.size > 0 && !allChecked}
                  disabled={busy}
                  onChange={() => {
                    setChecked(allChecked ? new Set() : new Set(rows.map((r) => r.index)));
                  }}
                />
              </Table.Th>
            )}
            <Table.Th>Target</Table.Th>
            <Table.Th>Field</Table.Th>
            <Table.Th>{conflicted ? "Expected" : "Step saw"}</Table.Th>
            <Table.Th>{conflicted ? "Current" : "Proposed"}</Table.Th>
            <Table.Th>{conflicted ? "Proposed" : "Now"}</Table.Th>
          </Table.Tr>
        </Table.Thead>
        <Table.Tbody>
          {fold.shown.map((row) => {
            const now = currentOf(row, targets);
            const gone = missing.has(targetKey(row.target));
            const changed = now !== undefined && !sameValue(now, row.old);
            const nowCell = (
              <Table.Td
                data-testid="now"
                data-changed={changed ? "true" : undefined}
                style={changed ? { color: tc("warning"), fontWeight: 600 } : undefined}
                c={changed ? undefined : "dimmed"}
              >
                {gone ? "no longer in the library" : now === undefined ? "…" : formatValue(now)}
                {changed && " (changed)"}
              </Table.Td>
            );
            const proposedCell = (
              <Table.Td
                data-testid="proposed"
                data-new={row.op === "delete" ? "" : formatValue(row.new)}
              >
                {row.op === "delete" ? (
                  <Diff old={formatValue(row.old)} new="" empty="(remove)" />
                ) : (
                  <Diff old={formatValue(row.old)} new={formatValue(row.new)} />
                )}
              </Table.Td>
            );
            return (
              <Table.Tr key={row.index} data-testid="field-change" data-field={row.field}>
                {!conflicted && (
                  <Table.Td>
                    <Checkbox
                      aria-label={`Accept ${row.field} of ${labelOf(row)}`}
                      checked={checked.has(row.index)}
                      disabled={busy}
                      onChange={() => {
                        setChecked((s) => {
                          const next = new Set(s);
                          if (next.has(row.index)) next.delete(row.index);
                          else next.add(row.index);
                          return next;
                        });
                      }}
                    />
                  </Table.Td>
                )}
                <Table.Td>{labelOf(row)}</Table.Td>
                <Table.Td>
                  <Text size="sm" ff="monospace">
                    {row.field}
                  </Text>
                  <FieldNotes row={row} />
                </Table.Td>
                <Table.Td data-testid="old" c="dimmed">
                  {formatValue(row.old)}
                </Table.Td>
                {conflicted ? nowCell : proposedCell}
                {conflicted ? proposedCell : nowCell}
              </Table.Tr>
            );
          })}
        </Table.Tbody>
      </Table>
      {fold.control}
      {error && <Alert color="red">{error.message}</Alert>}
      {sent !== null ? (
        <HeaderActions>
          <Text size="sm" c="dimmed" data-testid="decision-sent">
            {sent}
          </Text>
        </HeaderActions>
      ) : (
        <>
          {!conflicted && <NoteField value={note} onChange={setNote} />}
          <HeaderActions>
            {failedMove ? null : conflicted ? (
              <Button
                size="xs"
                loading={repropose.isPending}
                onClick={() => {
                  repropose.mutate();
                }}
              >
                Propose again on current values
              </Button>
            ) : (
              <Button
                size="xs"
                disabled={checked.size === 0}
                loading={decide.isPending}
                onClick={() => {
                  decide.mutate({
                    decision: "accept",
                    ...(allChecked ? {} : { accepted: [...checked].sort((a, b) => a - b) }),
                  });
                }}
              >
                {allChecked ? "Accept" : "Accept selected"}
              </Button>
            )}
            {item.back_to && item.back_album && (
              <Tooltip
                multiline
                w={300}
                label={`Discard this and reopen ${item.back_to} for this album. Tags already written stay.`}
              >
                <Button
                  size="xs"
                  variant="default"
                  loading={back.isPending}
                  onClick={() => {
                    back.mutate();
                  }}
                >
                  Back to {item.back_to}
                </Button>
              </Tooltip>
            )}
            <Tooltip
              multiline
              w={300}
              disabled={!isFileMove(item)}
              label="Leaves the album in staging with its tags as they are now, and ends its part of the run."
            >
              <Button
                size="xs"
                color="red"
                variant="light"
                loading={decide.isPending}
                onClick={() => {
                  decide.mutate({ decision: "reject" });
                }}
              >
                Reject
              </Button>
            </Tooltip>
          </HeaderActions>
        </>
      )}
    </ItemCard>
  );
}

// -- review gates (REVIEW-QUEUE-13) --------------------------------------------------------

const REJECT_SAYS = {
  stop: "Reject stops the run. Changes it already applied stay.",
  undo: "Reject undoes this run's tag changes, then stops the run.",
} as const;

function GateCard({
  item,
  gate,
  focused,
}: {
  item: QueueItem;
  gate: ReviewGate;
  focused: boolean;
}) {
  const queryClient = useQueryClient();
  const markItem = useContext(DecidedContext);
  const markDecided = (jobId?: string | null) => {
    markItem(item.id, jobId);
  };
  const [note, setNote] = useState("");
  const decide = useMutation({
    mutationFn: async (decision: "continue" | "reject") =>
      ok(
        await api.POST("/api/reviews/{gate_id}/decision", {
          params: { path: { gate_id: gate.id } },
          body: { decision, note: note.trim() === "" ? null : note.trim() },
        }),
      ),
    onSuccess: () => {
      markDecided();
      void queryClient.invalidateQueries({ queryKey: ["review"] });
    },
  });
  // One album at a time (F-DASHBOARD DASHBOARD-11, -12); only on gates of several albums.
  const perAlbum = useMutation({
    mutationFn: async (v: { decision: "continue" | "reject"; album: string }) =>
      ok(
        await api.POST("/api/reviews/{gate_id}/decision", {
          params: { path: { gate_id: gate.id } },
          body: {
            decision: v.decision,
            note: note.trim() === "" ? null : note.trim(),
            albums: [v.album],
          },
        }),
      ),
    onSuccess: () => void queryClient.invalidateQueries({ queryKey: ["review"] }),
  });
  // REVIEW-14: an `edit: true` gate holds edits until its albums are continued.
  const [held, setHeld] = useState<Pending>(() => fromHeld(gate.edits ?? []));
  const saveHeld = useMutation({
    mutationFn: async (next: Pending) =>
      ok(
        await api.PUT("/api/reviews/{gate_id}/edits", {
          params: { path: { gate_id: gate.id } },
          body: { edits: toRequest(next) },
        }),
      ),
  });
  const heldFor = (albumId: string): Pending =>
    Object.fromEntries(Object.entries(held).filter(([, p]) => p.album === albumId));
  const onHeld = (albumId: string) => (next: Pending) => {
    const others = Object.entries(held).filter(([, p]) => p.album !== albumId);
    const merged = { ...Object.fromEntries(others), ...next };
    setHeld(merged);
    saveHeld.mutate(merged);
  };
  const heldCount = Object.values(held).reduce((n, p) => n + Object.keys(p.changes).length, 0);
  const decided = perAlbum.data?.album_decisions ?? gate.album_decisions ?? {};
  const several = gate.albums.length > 1;
  const undecided = gate.albums.filter((a) => !(a.target.id in decided)).length;
  const onTimeout = gate.on_timeout ?? "reject";
  return (
    <ItemCard
      item={item}
      focused={focused}
      title={
        <Group gap="xs">
          <Text fw={500}>Review gate</Text>
          <Text size="sm" c="dimmed">
            step {gate.step_id}
          </Text>
        </Group>
      }
    >
      {gate.deadline && (
        <Text size="sm" data-testid="deadline">
          If nobody decides by {time(gate.deadline)}, it will {onTimeout} automatically.
        </Text>
      )}
      {gate.albums.map((album) => {
        const verdict = decided[album.target.id];
        return (
          <Stack key={targetKey(album.target)} gap={4}>
            {gate.edit ? (
              <Stack gap={4} data-testid="gate-album-edit">
                <Text fw={500}>{album.label}</Text>
                {album.message && <Text size="sm">{album.message}</Text>}
                {verdict === undefined && (
                  <AlbumCheckView
                    profile={gate.profile}
                    albumId={album.target.id}
                    source={{ kind: "run", runId: gate.run_id }}
                    show={{ album: Object.keys(album.shown ?? {}) }}
                    held={{
                      pending: heldFor(album.target.id),
                      onChange: onHeld(album.target.id),
                      saving: saveHeld.isPending,
                    }}
                  />
                )}
                <GateChanges album={album} profile={gate.profile} />
              </Stack>
            ) : (
              <GateAlbumView album={album} />
            )}
            {several && verdict !== undefined && (
              <TokenBadge
                token={verdict === "continued" ? "success" : "danger"}
                data-testid="album-decided"
              >
                {verdict}
              </TokenBadge>
            )}
            {several && verdict === undefined && !decide.isSuccess && (
              <Group gap="xs" data-testid="album-actions">
                <Button
                  size="compact-xs"
                  variant="light"
                  disabled={perAlbum.isPending || decide.isPending}
                  onClick={() => {
                    perAlbum.mutate({ decision: "continue", album: album.target.id });
                  }}
                >
                  Continue this album
                </Button>
                <Button
                  size="compact-xs"
                  variant="subtle"
                  color="red"
                  disabled={perAlbum.isPending || decide.isPending}
                  onClick={() => {
                    perAlbum.mutate({ decision: "reject", album: album.target.id });
                  }}
                >
                  Reject this album
                </Button>
              </Group>
            )}
          </Stack>
        );
      })}
      {perAlbum.error && <Alert color="red">{perAlbum.error.message}</Alert>}
      {saveHeld.error && <Alert color="red">{saveHeld.error.message}</Alert>}
      {decide.error && <Alert color="red">{decide.error.message}</Alert>}
      {decide.isSuccess ? (
        <HeaderActions>
          <Text size="sm" c="dimmed" data-testid="decision-sent">
            {decide.data.state === "continued" ? "Continued." : "Rejected."}
          </Text>
        </HeaderActions>
      ) : (
        <>
          <Group gap="xs" align="flex-end">
            <NoteField value={note} onChange={setNote} />
            <Text size="xs" c="dimmed" data-testid="reject-says">
              {REJECT_SAYS[gate.on_reject]}
              {gate.edit && " To drop only your edits, use Discard edits."}
            </Text>
          </Group>
          <HeaderActions>
            <Button
              size="xs"
              loading={decide.isPending && decide.variables === "continue"}
              disabled={decide.isPending}
              onClick={() => {
                decide.mutate("continue");
              }}
            >
              {several && undecided < gate.albums.length
                ? "Continue the rest"
                : gate.edit && heldCount > 0
                  ? "Write edits and continue"
                  : "Continue"}
            </Button>
            <Button
              size="xs"
              color="red"
              variant="light"
              loading={decide.isPending && decide.variables === "reject"}
              disabled={decide.isPending}
              onClick={() => {
                decide.mutate("reject");
              }}
            >
              {several && undecided < gate.albums.length
                ? "Reject the rest"
                : gate.edit
                  ? several
                    ? "Reject albums"
                    : "Reject album"
                  : "Reject"}
            </Button>
          </HeaderActions>
        </>
      )}
    </ItemCard>
  );
}

function GateAlbumView({ album }: { album: GateAlbum }) {
  const { profile } = useProfile();
  const shown = Object.entries(album.shown ?? {});
  const conflicted = album.conflicted ?? [];
  const foldShown = useFold(shown);
  return (
    <Stack gap={4} data-testid="gate-album">
      <Group gap="xs">
        <Text fw={500}>{album.label}</Text>
        {album.imported_by_run && <TokenBadge token="success">imported by this run</TokenBadge>}
      </Group>
      {album.message && <Text size="sm">{album.message}</Text>}
      {shown.length > 0 && (
        <Table {...GATE_TABLE} data-testid="gate-shown">
          <Table.Tbody>
            {foldShown.shown.map(([field, value]) => (
              <Table.Tr key={field}>
                <Table.Td ff="monospace" w={160}>
                  {field}
                </Table.Td>
                <Table.Td>{formatValue(value)}</Table.Td>
              </Table.Tr>
            ))}
          </Table.Tbody>
        </Table>
      )}
      {foldShown.control}
      <GateChanges album={album} profile={profile ?? ""} />
      {conflicted.length > 0 && (
        <Text size="sm" style={{ color: tc("warning") }}>
          ⚠ Conflicted ChangeSets:{" "}
          {conflicted.map((id, n) => (
            <span key={id}>
              {n > 0 && ", "}
              <Anchor component={Link} to={reviewLink(profile, "item", id)}>
                {id}
              </Anchor>
            </span>
          ))}
        </Text>
      )}
    </Stack>
  );
}

/** A FileChangeSet that also changes fields besides its date stamp (COVERS-RESIZE-6): its
 * rationale says what, since the file list alone doesn't. */
function carriesChanges(cs: ChangeSet): boolean {
  return cs.targets.some((t) => t.changes.some((c) => c.field !== cs.stamp?.field));
}

/** A field change's reason, confidence and warnings, e.g. from an AI step (AI-TAG-10). */
function FieldNotes({ row }: { row: FieldRow }) {
  if (row.rationale === null && row.confidence === null && row.warnings.length === 0) return null;
  return (
    <Stack gap={0} data-testid="field-notes">
      {row.confidence !== null && (
        <Text size="xs" c="dimmed">
          {Math.round(row.confidence * 100)}% sure
        </Text>
      )}
      {row.rationale !== null && (
        <Text size="xs" c="dimmed">
          {row.rationale}
        </Text>
      )}
      {row.warnings.map((w) => (
        <Text key={w} size="xs" style={{ color: tc("warning") }} data-testid="field-warning">
          ⚠ {WARNINGS[w] ?? w}
        </Text>
      ))}
    </Stack>
  );
}

const WARNINGS: Record<string, string> = {
  not_in_vocabulary: "not in the vocabulary; tick it to accept",
};

/** "Show what was sent" for a ChangeSet from an AI step: the request again, from the input
 * it keeps (S-AI-TAG AI-TAG-12). */
function SentToAI({ changeset }: { changeset: ChangeSet }) {
  const [open, setOpen] = useState(false);
  const ai = changeset.ai_input;
  if (!ai) return null;
  return (
    <>
      <Anchor
        component="button"
        type="button"
        size="xs"
        onClick={() => {
          setOpen(true);
        }}
      >
        Show what was sent
      </Anchor>
      <AIRequestPreview
        profile={changeset.profile}
        task={ai.task}
        input={ai.input}
        provider={ai.provider ?? null}
        cacheKey={`changeset:${changeset.id}`}
        opened={open}
        onClose={() => {
          setOpen(false);
        }}
        title="What the AI request sent"
      />
    </>
  );
}

/** Albums per page in a bulk item's full list; the first page doubles as the samples. */
const BULK_PAGE = 20;

/** A Library-page run's many ChangeSets as one item: counts, then every album, each with its
 * own decision; Accept / Reject all decide the rest at once (LIBRARY-HUB-16). */
function BulkReviewCard({
  item,
  bulk,
  focused,
}: {
  item: QueueItem;
  bulk: NonNullable<QueueItem["bulk"]>;
  focused: boolean;
}) {
  const queryClient = useQueryClient();
  const [page, setPage] = useState(1);
  const [confirm, setConfirm] = useState<"accept" | "reject" | null>(null);
  const changes = useQuery({
    queryKey: ["run-changes", item.run_id, item.step_id, page],
    queryFn: async () =>
      ok(
        await api.GET("/api/runs/{run_id}/changes", {
          params: {
            path: { run_id: item.run_id },
            query: {
              step: item.step_id ?? undefined,
              state: "proposed",
              offset: (page - 1) * BULK_PAGE,
              limit: BULK_PAGE,
            },
          },
        }),
      ),
  });
  const decideAllUndecided = useMutation({
    mutationFn: async (decision: "accept" | "reject") =>
      ok(
        await api.POST("/api/runs/{run_id}/decisions", {
          params: { path: { run_id: item.run_id } },
          body: { decision },
        }),
      ),
    onSettled: () => {
      setConfirm(null);
      void queryClient.invalidateQueries({ queryKey: ["review"] });
      void queryClient.invalidateQueries({ queryKey: ["run-changes", item.run_id] });
    },
  });
  const undecided = changes.data?.total ?? bulk.total;
  return (
    <ItemCard
      item={item}
      focused={focused}
      title={
        <Group gap="xs">
          <Text fw={500}>Bulk review</Text>
          <Text size="sm" c="dimmed" data-testid="bulk-total">
            {count(undecided, "album")} waiting, from step {item.step_id}
          </Text>
        </Group>
      }
    >
      <Stack gap="xs" data-testid="bulk-review">
        <Group gap="xs">
          <Button
            size="xs"
            variant="light"
            onClick={() => {
              setConfirm("accept");
            }}
          >
            Accept all {undecided}
          </Button>
          <Button
            size="xs"
            variant="light"
            color="red"
            onClick={() => {
              setConfirm("reject");
            }}
          >
            Reject all {undecided}
          </Button>
        </Group>
        {decideAllUndecided.error && <Alert color="red">{decideAllUndecided.error.message}</Alert>}
        <Table data-testid="bulk-summary">
          <Table.Thead>
            <Table.Tr>
              <Table.Th>Field</Table.Th>
              <Table.Th>Change</Table.Th>
              <Table.Th>Albums</Table.Th>
            </Table.Tr>
          </Table.Thead>
          <Table.Tbody>
            {bulk.fields.flatMap((f) =>
              f.pairs.map((p, i) => (
                <Table.Tr key={`${f.field}:${String(i)}`}>
                  <Table.Td>{i === 0 ? `${f.field} (${String(f.count)})` : ""}</Table.Td>
                  <Table.Td>
                    {p.op === "delete"
                      ? `${formatValue(p.old)} → (deleted)`
                      : `${formatValue(p.old)} → ${formatValue(p.new)}`}
                  </Table.Td>
                  <Table.Td>{p.count}</Table.Td>
                </Table.Tr>
              )),
            )}
          </Table.Tbody>
        </Table>
        <Text size="xs" c="dimmed">
          Every album below can be decided on its own; Accept all / Reject all then decides only the
          ones still waiting.
        </Text>
        {changes.error && <Alert color="red">{changes.error.message}</Alert>}
        {(changes.data?.items ?? []).map((c) => (
          <ChangeSetCard
            key={c.changeset.id}
            item={{
              ...item,
              kind: "changeset",
              id: c.changeset.id,
              changeset: c.changeset,
              state: c.state,
              busy: c.busy,
              bulk: null,
            }}
            focused={false}
          />
        ))}
        {undecided > BULK_PAGE && (
          <nav aria-label="Bulk review pages">
            <Pagination
              size="sm"
              total={Math.ceil(undecided / BULK_PAGE)}
              value={page}
              onChange={setPage}
            />
          </nav>
        )}
      </Stack>
      <Modal
        opened={confirm !== null}
        onClose={() => {
          setConfirm(null);
        }}
        title={confirm === "accept" ? "Accept all waiting changes?" : "Reject all waiting changes?"}
      >
        <Stack gap="sm">
          <Text size="sm">
            {confirm === "accept" ? "Accept" : "Reject"} the {count(undecided, "album")} still
            waiting in this run. Albums you already decided stay as they are.
            {confirm === "accept" && " Undo this run on its run page reverses them."}
          </Text>
          <Group justify="flex-end">
            <Button
              variant="default"
              onClick={() => {
                setConfirm(null);
              }}
            >
              Cancel
            </Button>
            <Button
              color={confirm === "reject" ? "red" : undefined}
              loading={decideAllUndecided.isPending}
              onClick={() => {
                if (confirm !== null) decideAllUndecided.mutate(confirm);
              }}
            >
              {confirm === "accept" ? "Accept all" : "Reject all"}
            </Button>
          </Group>
        </Stack>
      </Modal>
    </ItemCard>
  );
}
