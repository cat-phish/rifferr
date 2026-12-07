import { type QueryKey, useQueries, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef } from "react";
import { api, ok } from "../api/client";
import type { QueueItem, RunDetail, RunEvent } from "../api/types";
import { publishAppEvent } from "../lib/appEvents";
import { useEventStream } from "./useEventStream";

/** Events the app follows on ``/api/events``: run-level ones for the runs list
 * (UI-SHELL-9), the ones that change the review queue (REVIEW-QUEUE-10) and the
 * trigger events (F-TRIGGERS TRIGGERS-24). */
export const APP_EVENTS = [
  "run.started",
  "run.waiting_review",
  "run.resumed",
  "run.finished",
  "review.requested",
  "review.resolved",
  "review.decided",
  "import.requested",
  "import.resolved",
  "cleanup.requested",
  "cleanup.resolved",
  "cover.requested",
  "cover.resolved",
  "move.requested",
  "move.resolved",
  "prune.requested",
  "prune.resolved",
  "choice.requested",
  "choice.resolved",
  // AI suggestions arrive on choice cards, and bulk progress (F-AI-SUGGEST).
  "choice.ai_suggested",
  "ai.job.progress",
  "ai.job.finished",
  "changeset.proposed",
  "changeset.applied",
  "changeset.rejected",
  "changeset.conflicted",
  "changeset.undone",
  "job.finished",
  // An album's lane and step progress, for the queue's album blocks (UI-REFRESH-14).
  "lane.started",
  "lane.waiting",
  "lane.resumed",
  "lane.finished",
  "run.step.started",
  "run.step.finished",
  "trigger.fired",
  "trigger.skipped",
  "trigger.error",
  "inbox.changed",
] as const;

/** What waits for a decision in ``profile`` (REVIEW-QUEUE-1). Items a decision job
 * holds aren't waiting any more, so they are left out (REVIEW-QUEUE-19). */
export function useReviewQueue(profile: string | null) {
  return useQuery({
    queryKey: ["review", profile],
    enabled: profile !== null,
    queryFn: async () =>
      ok(await api.GET("/api/review", { params: { query: { profile: profile ?? undefined } } })),
    select: (items) => items.filter((i) => !i.busy),
  });
}

/** The profile's workflows with their steps (`may_wait` per step), for the review
 * page's workflows and stage tabs (UI-REFRESH-13, -22). Same queries and cache as the
 * workflows pages. */
export function useWorkflowSteps(profile: string | null) {
  const list = useQuery({
    queryKey: ["workflows", profile],
    enabled: profile !== null,
    queryFn: async () =>
      ok(await api.GET("/api/workflows", { params: { query: { profile: profile ?? "" } } })),
  });
  const names = (list.data ?? []).filter((w) => w.valid).map((w) => w.name);
  const details = useQueries({
    queries: names.map((name) => ({
      queryKey: ["workflow", profile, name],
      retry: false,
      queryFn: async () =>
        ok(
          await api.GET("/api/workflows/{name}", {
            params: { path: { name }, query: { profile: profile ?? "" } },
          }),
        ),
    })),
  });
  return details.flatMap((d) => (d.data ? [d.data] : []));
}

/** Keep the runs list and the review queue (and the ChangeSets shown in it) current from
 * ``/api/events``. Mounted once, by the app shell, so the app holds one connection. */
export function useAppEvents(onEvent?: (event: RunEvent) => void): void {
  const queryClient = useQueryClient();
  const batch = useRef({
    keys: new Map<string, QueryKey>(),
    timer: undefined as number | undefined,
  });
  useEffect(() => {
    const pending = batch.current;
    return () => {
      window.clearTimeout(pending.timer);
      pending.timer = undefined;
      pending.keys.clear();
    };
  }, [queryClient]);
  const invalidate = (queryKey: QueryKey) => {
    const pending = batch.current;
    pending.keys.set(JSON.stringify(queryKey), queryKey);
    // Flush a trailing batch even if a run keeps producing events.
    pending.timer ??= window.setTimeout(() => {
      pending.timer = undefined;
      for (const key of pending.keys.values()) {
        void queryClient.invalidateQueries({ queryKey: key });
      }
      pending.keys.clear();
    }, 250);
  };

  useEventStream<RunEvent>("/api/events", {
    types: APP_EVENTS,
    onEvent: (type, data) => {
      const event = data.type === type ? data : { ...data, type };
      publishAppEvent(event);
      // The review queue's album blocks follow their run's lanes (UI-REFRESH-14).
      const jobKind = type === "job.finished" ? event.data.kind : undefined;
      const undoJob = jobKind === "undo" || jobKind === "reopen" || jobKind === "import_undo";
      if (type.startsWith("lane.") || type.startsWith("run.") || undoJob) {
        invalidate(["run", event.run_id]);
        // Albums move between the Pipeline tab's stages (UI-REFRESH-24).
        invalidate(["pipeline"]);
      }
      if (type.startsWith("lane.") || type.startsWith("run.step.")) {
        onEvent?.(event);
        return;
      }
      if (type.startsWith("run.") || type === "trigger.fired") {
        invalidate(["runs"]);
      }
      // The dashboard's inbox and recent imports (F-DASHBOARD DASHBOARD-15).
      if (
        type.startsWith("run.") ||
        type.startsWith("trigger.") ||
        type.startsWith("inbox.") ||
        type === "job.finished" // an import undo marks its input undone
      ) {
        invalidate(["inbox"]);
      }
      if (type === "run.finished" || type === "job.finished") {
        invalidate(["imports"]);
      }
      if (type.startsWith("inbox.") || type.startsWith("ai.job.")) return;
      if (type.startsWith("trigger.")) {
        invalidate(["triggers"]);
        return;
      }
      invalidate(["review"]);
      if (
        undoJob ||
        jobKind === "review_decision" ||
        type.endsWith(".resolved") ||
        type === "review.decided" ||
        type === "run.waiting_review" ||
        type === "run.resumed" ||
        type === "run.finished"
      ) {
        invalidate(["decisions"]);
      }
      if (type.startsWith("changeset.") || type === "job.finished") {
        const result = event.data.result as { changeset_id?: unknown } | null | undefined;
        const changeset = event.data.changeset_id ?? result?.changeset_id;
        const album = event.data.album_id;
        if (typeof changeset === "string") invalidate(["changeset-current", changeset]);

        const run = queryClient.getQueryData<RunDetail>(["run", event.run_id]);
        const items = queryClient
          .getQueriesData<QueueItem[]>({ queryKey: ["review"] })
          .flatMap(([, queue]) => queue?.filter((item) => item.run_id === event.run_id) ?? []);
        const albums = new Set<string>();
        if (typeof album === "string") albums.add(album);
        else if (typeof changeset === "string") {
          for (const item of items) {
            if (item.id !== changeset) continue;
            for (const id of changeAlbums(item)) albums.add(id);
          }
        }

        for (const item of items) {
          const affected = changeAlbums(item);
          if (
            item.changeset &&
            (albums.size ? affected.some((id) => albums.has(id)) : changeset === undefined)
          ) {
            invalidate(["changeset-current", item.id]);
          }
        }
        // Older payloads can omit album IDs. Use the affected run's visible albums and lanes.
        if (albums.size === 0) {
          for (const item of items) {
            for (const id of changeAlbums(item)) albums.add(id);
            for (const a of item.gate?.albums ?? []) albums.add(a.target.id);
          }
          for (const lane of run?.lanes ?? []) albums.add(lane.key);
        }
        const profile = event.data.profile ?? run?.profile ?? items[0]?.profile;
        for (const [key] of queryClient.getQueriesData({ queryKey: ["album-check"] })) {
          const [, keyProfile, keyAlbum] = key;
          if (
            typeof keyAlbum === "string" &&
            albums.has(keyAlbum) &&
            (profile === undefined || keyProfile === profile)
          ) {
            invalidate(key);
          }
        }
      }
      onEvent?.(event);
    },
  });
}

function changeAlbums(item: QueueItem): string[] {
  const change = item.changeset;
  return [
    ...(change?.album ? [change.album.id] : []),
    ...(item.back_album ? [item.back_album] : []),
    ...(change?.targets ?? []).flatMap(({ target }) =>
      target.scope === "album" ? [target.id] : [],
    ),
  ];
}

/** A workflow's live albums by step (UI-REFRESH-24), refreshed by the app's event stream. */
export function usePipeline(profile: string | null, workflow: string | undefined) {
  return useQuery({
    queryKey: ["pipeline", profile, workflow ?? null],
    enabled: profile !== null && workflow !== undefined && workflow !== "",
    queryFn: async () =>
      ok(
        await api.GET("/api/pipeline", {
          params: { query: { profile: profile ?? undefined, workflow } },
        }),
      ),
  });
}
