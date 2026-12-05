import { Alert, Button, Checkbox, Group, List, Menu, Modal, Stack, Text } from "@mantine/core";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { api, ok } from "../api/client";
import type { components } from "../api/schema";
import { useEventStream } from "../hooks/useEventStream";
import { useProfile } from "../hooks/useProfile";
import { tc } from "../theme";

type Decision = components["schemas"]["DecisionOut"];

const UNDO_SAYS =
  "Its changes from that step on are undone, newest first, and it waits at that step again. " +
  "Remembered artist names stay: remove them in Settings.";

/** Not a step id: a step id never starts with a NUL. */
const START_OVER = "\u0000start-over";

/** Steps undo can't revert: they run again (UNDO-STEP-16). */
function NotUndone({ steps }: { steps: readonly string[] }) {
  if (steps.length === 0) return null;
  return (
    <Alert color="orange" data-testid="undo-not-undone">
      Not undone, and run again: {steps.join(", ")}. Rifferr has no record of what these steps
      changed (beets or shell commands, file cleanup).
    </Alert>
  );
}

function useRefresh() {
  const queryClient = useQueryClient();
  return () => {
    for (const key of ["review", "pipeline", "run"])
      void queryClient.invalidateQueries({ queryKey: [key] });
  };
}

interface JobDone {
  job_id?: string;
  state?: string;
  error?: string | null;
  result?: unknown;
}

type Sent = AlbumAt & { job: string };

const albumKey = (a: { run_id: string; album_id: string }) => `${a.run_id}:${a.album_id}`;

type Done = Record<string, JobDone>;

/** Keeps ``job.finished`` events by job id while ``on``; each one refreshes the queue. */
function useJobsDone(
  on: boolean,
  setDone: (update: (d: Done) => Done) => void,
  refresh: () => void,
): void {
  useEventStream<{ data: JobDone }>(on ? "/api/events" : null, {
    types: ["job.finished"],
    onEvent: (_type, event) => {
      const id = event.data.job_id;
      if (id === undefined) return;
      setDone((d) => ({ ...d, [id]: event.data }));
      refresh();
    },
  });
}

function changedFiles(d: JobDone | undefined): string[] {
  const files = (d?.result as { changed_files?: unknown } | null | undefined)?.changed_files;
  return Array.isArray(files) ? files.map(String) : [];
}

function outcome(sent: readonly Sent[], done: Done) {
  if (sent.length === 0) return "none";
  if (sent.some((s) => done[s.job] === undefined)) return "pending";
  return sent.every((s) => done[s.job]?.state === "succeeded") ? "ok" : "failed";
}

/** How the queued send-backs went (UNDO-STEP-3): each one that stopped says why; one
 * stopped by files changed since a move can go back anyway (LIBRARY-MOVE-15). */
function SentBack({
  sent,
  done,
  forcing,
  onForce,
}: {
  sent: readonly Sent[];
  done: Done;
  forcing: boolean;
  onForce: (albums: AlbumAt[], files: string[]) => void;
}) {
  const finished = sent.filter((s) => done[s.job] !== undefined);
  if (finished.length < sent.length)
    return (
      <Text size="sm" c="dimmed" data-testid="undo-sending">
        Sending back… {String(finished.length)} of {String(sent.length)} done
      </Text>
    );
  const failed = sent.filter((s) => done[s.job]?.state !== "succeeded");
  if (failed.length === 0) return null;
  const forceable = failed.filter((s) => changedFiles(done[s.job]).length > 0);
  return (
    <Alert color="orange" data-testid="undo-failed">
      <Text size="sm">
        {String(failed.length)} not sent back, {String(sent.length - failed.length)} sent back:
      </Text>
      <List size="sm" style={{ maxHeight: 200, overflowY: "auto" }}>
        {failed.map((s) => {
          const files = changedFiles(done[s.job]).length;
          return (
            <List.Item key={s.job}>
              {s.label}:{" "}
              {files > 0
                ? `${String(files)} file${files === 1 ? "" : "s"} changed since they were moved`
                : (done[s.job]?.error ?? "failed")}
            </List.Item>
          );
        })}
      </List>
      {forceable.length > 0 && (
        <>
          <Text size="sm" mt="xs">
            These files changed since they were moved. Usually a later step rewrote their tags, but
            the change could also come from outside Rifferr, like a tag editor or another program.
            Sending back anyway moves the files back as they are now, keeping any such changes.
          </Text>
          <Button
            size="xs"
            color="orange"
            mt="xs"
            loading={forcing}
            data-testid="undo-force"
            onClick={() => {
              onForce(
                forceable,
                forceable.flatMap((s) => changedFiles(done[s.job])),
              );
            }}
          >
            Send {forceable.length === 1 ? "it" : String(forceable.length)} back anyway
          </Button>
        </>
      )}
    </Alert>
  );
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
  const [step, setStep] = useState<{
    id: string;
    startOver: boolean;
    notUndone: string[];
    currentProblem: string | null;
  } | null>(null);
  const [useCurrent, setUseCurrent] = useState(true);
  const [sent, setSent] = useState<Sent[]>([]);
  const [done, setDone] = useState<Done>({});
  const refresh = useRefresh();
  // Open until every send-back succeeded; heard from before the POST, which a job can beat.
  const modalOpen = step !== null && outcome(sent, done) !== "ok";
  useJobsDone(modalOpen, setDone, refresh);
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
    mutationFn: async ({
      to,
      current,
      force,
    }: {
      to: string;
      current: boolean;
      force?: string[];
    }) =>
      ok(
        await api.POST("/api/runs/{run_id}/lanes/{album_id}/reopen", {
          params: { path: { run_id: runId, album_id: album } },
          body: { to_step: to, workflow: current ? "current" : "stored", ...(force && { force }) },
        }),
      ),
    onSuccess: ({ job_id }) => {
      setSent([{ run_id: runId, album_id: album, label, job: job_id }]);
      refresh();
    },
  });
  const current = !!targets.data?.workflow_changed && useCurrent && !step?.currentProblem;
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
                setSent([]);
                setUseCurrent(true);
                setStep({
                  id: s.id,
                  startOver: s.start_over,
                  notUndone: s.not_undone ?? [],
                  currentProblem: s.current_problem ?? null,
                });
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
        opened={modalOpen}
        onClose={() => {
          setStep(null);
        }}
        title={
          step?.startOver ? `Start ${label} over?` : `Send ${label} back to ${step?.id ?? ""}?`
        }
      >
        <Stack gap="sm">
          <Text size="sm">{UNDO_SAYS}</Text>
          <NotUndone steps={step?.notUndone ?? []} />
          {targets.data?.workflow_changed && (
            <CurrentWorkflow
              checked={useCurrent && !step?.currentProblem}
              problem={step?.currentProblem ?? null}
              onChange={setUseCurrent}
            />
          )}
          {reopen.error && (
            <Text size="sm" style={{ color: tc("danger") }} data-testid="undo-album-error">
              {reopen.error.message}
            </Text>
          )}
          <SentBack
            sent={sent}
            done={done}
            forcing={reopen.isPending}
            onForce={(_albums, force) => {
              if (step) reopen.mutate({ to: step.id, current, force });
            }}
          />
          <Group justify="flex-end">
            <Button
              loading={reopen.isPending}
              disabled={sent.length > 0}
              data-testid="undo-album-confirm"
              onClick={() => {
                if (step) reopen.mutate({ to: step.id, current });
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
  if (profile === null) return null;
  return (
    <Group gap={0} wrap="nowrap">
      <Button
        size="xs"
        variant="default"
        disabled={!latest}
        loading={undo.isPending}
        title={latest ? says(latest) : "Nothing to undo yet"}
        data-testid="undo-last"
        style={{ borderTopRightRadius: 0, borderBottomRightRadius: 0 }}
        onClick={() => {
          if (latest) undo.mutate(latest.ids);
        }}
        visibleFrom="sm"
      >
        {latest ? `Undo ${latest.label}` : "Nothing to undo yet"}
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
          <Menu.Label>{list.length ? "Undo a recent decision" : "No decisions yet"}</Menu.Label>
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

export type AlbumAt = { run_id: string; album_id: string; label: string };

/** "Undo from here…" for many albums (UNDO-STEP-11 .. -14): start them over, or send them
 * back to a step every one of them passed. Albums that can't go back are listed. */
export function BulkUndoMenu({
  albums,
  button = "Undo from here…",
}: {
  albums: readonly AlbumAt[];
  button?: string;
}) {
  const [opened, setOpened] = useState(false);
  const [step, setStep] = useState<string | null>(null);
  const [useCurrent, setUseCurrent] = useState(true);
  const [sent, setSent] = useState<Sent[]>([]);
  const [done, setDone] = useState<Done>({});
  const refresh = useRefresh();
  const modalOpen = step !== null && outcome(sent, done) !== "ok";
  useJobsDone(modalOpen, setDone, refresh);
  const refs = albums.map((a) => ({ run_id: a.run_id, album_id: a.album_id }));
  const check = useQuery({
    queryKey: ["reopen-check", refs],
    enabled: opened && refs.length > 0,
    retry: false,
    queryFn: async () => ok(await api.POST("/api/reopen/check", { body: { albums: refs } })),
  });
  const reopen = useMutation({
    mutationFn: async ({
      to,
      these = albums,
      force = [],
    }: {
      to: string;
      these?: readonly AlbumAt[];
      force?: string[];
    }) => {
      const workflow: "current" | "stored" =
        check.data?.workflow_changed && useCurrent ? "current" : "stored";
      const unique = [...new Map(these.map((a) => [albumKey(a), a])).values()];
      const body = {
        albums: unique.map((a) => ({ run_id: a.run_id, album_id: a.album_id })),
        workflow,
        force,
      };
      const out = ok(
        await api.POST("/api/reopen", {
          body:
            to === START_OVER
              ? { ...body, start_over: true }
              : { ...body, start_over: false, to_step: to },
        }),
      );
      const skipped = new Set(out.skipped.map(albumKey));
      // jobs come in the order asked, the skipped albums left out
      const queued = unique.filter((a) => !skipped.has(albumKey(a)));
      return { out, fresh: queued.map((a, i) => ({ ...a, job: out.jobs[i] ?? "" })) };
    },
    onSuccess: ({ fresh }) => {
      const again = new Set(fresh.map(albumKey));
      setSent((prev) => [...prev.filter((p) => !again.has(albumKey(p))), ...fresh]);
      refresh();
    },
  });
  const skippedNow = reopen.data?.out.skipped ?? [];
  const n = String(albums.length - (check.data?.blocked.length ?? 0));
  const steps = check.data?.steps ?? [];
  if (albums.length === 0) return null;
  return (
    <>
      <Menu opened={opened} onChange={setOpened} position="bottom-end">
        <Menu.Target>
          <Button size="compact-xs" variant="subtle" data-testid="undo-bulk">
            {button}
          </Button>
        </Menu.Target>
        <Menu.Dropdown>
          {check.isError && <Menu.Label>{check.error.message}</Menu.Label>}
          {check.data && check.data.blocked.length > 0 && (
            <Menu.Label
              style={{ whiteSpace: "normal", maxWidth: 280 }}
              data-testid="undo-bulk-blocked"
            >
              {String(check.data.blocked.length)} can't go back now ({check.data.blocked[0]?.reason}
              {check.data.blocked.length > 1 ? ", …" : ""})
            </Menu.Label>
          )}
          {check.data && n !== "0" && (
            <Menu.Item
              data-testid="undo-bulk-start-over"
              onClick={() => {
                reopen.reset();
                setSent([]);
                setUseCurrent(true);
                setStep(START_OVER);
              }}
            >
              Start {n === "1" ? "this album" : `these ${n} albums`} over
            </Menu.Item>
          )}
          {n !== "0" &&
            steps.map((s) => (
              <Menu.Item
                key={s}
                data-testid={`undo-bulk-from-${s}`}
                onClick={() => {
                  reopen.reset();
                  setSent([]);
                  setUseCurrent(true);
                  setStep(s);
                }}
              >
                Send {n} back to {s}
              </Menu.Item>
            ))}
        </Menu.Dropdown>
      </Menu>
      <Modal
        opened={modalOpen || skippedNow.length > 0}
        onClose={() => {
          reopen.reset();
          setStep(null);
        }}
        title={
          step === START_OVER
            ? `Start ${n} albums over?`
            : `Send ${n} albums back to ${step ?? ""}?`
        }
      >
        <Stack gap="sm">
          <Text size="sm">{UNDO_SAYS}</Text>
          <NotUndone
            steps={
              step
                ? (check.data?.not_undone?.[step === START_OVER ? "start_over" : step] ?? [])
                : []
            }
          />
          {check.data?.workflow_changed && (
            <CurrentWorkflow checked={useCurrent} problem={null} onChange={setUseCurrent} bulk />
          )}
          <List
            size="sm"
            data-testid="undo-bulk-albums"
            style={{ maxHeight: 240, overflowY: "auto" }}
          >
            {albums.map((a) => (
              <List.Item key={`${a.run_id}:${a.album_id}`}>{a.label}</List.Item>
            ))}
          </List>
          {skippedNow.length > 0 && (
            <Alert color="orange" data-testid="undo-bulk-skipped">
              {String(reopen.data?.out.jobs.length ?? 0)} queued. Not sent back:
              <List size="sm">
                {skippedNow.map((s) => (
                  <List.Item key={`${s.run_id}:${s.album_id}`}>
                    {s.label}: {s.reason}
                  </List.Item>
                ))}
              </List>
            </Alert>
          )}
          {reopen.error && (
            <Text size="sm" style={{ color: tc("danger") }}>
              {reopen.error.message}
            </Text>
          )}
          <SentBack
            sent={sent}
            done={done}
            forcing={reopen.isPending}
            onForce={(these, force) => {
              if (step) reopen.mutate({ to: step, these, force });
            }}
          />
          <Group justify="flex-end">
            <Button
              loading={reopen.isPending}
              disabled={sent.length > 0 || reopen.isSuccess}
              data-testid="undo-bulk-confirm"
              onClick={() => {
                if (step) reopen.mutate({ to: step });
              }}
            >
              {step === START_OVER ? "Start over" : "Undo and send back"}
            </Button>
          </Group>
        </Stack>
      </Modal>
    </>
  );
}

/** UNDO-STEP-17: send back with the workflow file as it is now, not the run's copy. */
function CurrentWorkflow({
  checked,
  problem,
  onChange,
  bulk = false,
}: {
  checked: boolean;
  problem: string | null;
  onChange: (value: boolean) => void;
  bulk?: boolean;
}) {
  return (
    <Checkbox
      data-testid="undo-current-workflow"
      checked={checked}
      disabled={problem !== null}
      onChange={(e) => {
        onChange(e.currentTarget.checked);
      }}
      label="Use the newest workflow file (changed since this run started)"
      description={
        problem
          ? `Can't: ${problem}. The album goes back with the workflow as it was when the run started.`
          : "Ticked: steps added or changed since then run too. Unticked: the run keeps the" +
            " workflow as it was when it started, so new steps are skipped." +
            (bulk ? " Runs that can't switch are listed as not sent back." : "")
      }
    />
  );
}
