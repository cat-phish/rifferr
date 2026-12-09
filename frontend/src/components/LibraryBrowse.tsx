import {
  Alert,
  Anchor,
  Autocomplete,
  Badge,
  Button,
  Checkbox,
  Grid,
  Group,
  Modal,
  MultiSelect,
  SegmentedControl,
  Select,
  Stack,
  Text,
  TextInput,
} from "@mantine/core";
import { useDebouncedValue } from "@mantine/hooks";
import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Link, useNavigate } from "react-router";
import { ApiError, RequestOrder, api, ok } from "../api/client";
import type { components } from "../api/schema";
import type { ProfileSummary } from "../api/types";
import { BeetsTerm } from "./BeetsTerm";
import { CoverPicker } from "./CoverPicker";
import { SaveQueryModal } from "./LibraryOverview";
import {
  LETTERS,
  type LetterSelection,
  OTHER,
  covered,
  letterTerm,
  withLetters,
} from "../letterBar";
import { RecentEdits, type UndoResult } from "./RecentEdits";
import { type CellConflict, TagGrid } from "./TagGrid";
import { withProfile } from "../hooks/useProfile";
import { useProfileEventListener } from "../lib/profileEvents";
import {
  type AlbumSnapshot,
  type ColumnPrefs,
  ART_COLUMN,
  ART_WIDTH,
  DEFAULT_COLUMNS,
  DEFAULT_WIDTH,
  type Edit,
  type FieldValue,
  type ItemSnapshot,
  type Pending,
  type PendingTarget,
  type Row,
  type Scope,
  albumRow,
  cellKey,
  deleteEdit,
  itemRow,
  labelKey,
  listFields,
  loadPrefs,
  problemsByCell,
  rowKey,
  savePrefs,
  setEdit,
  show,
  toRequest,
  withEdit,
} from "../lib/grid";
import { tc } from "../theme";

/** Queries and checks wait this long after the last keystroke or edit. */
export const GRID_DELAY_MS = 300;
const DEFAULT_PAGE_SIZE = 100;
/** Albums a run from the Browse page takes unless "All N matching" is chosen. */
const RUN_LIMIT = 200;
// Same default as the backend LetterBar model, used until the profile summary loads.
const DEFAULT_SKIP_WORDS: readonly string[] = ["The"];
const STREAM_EVENTS = [
  "changeset.proposed",
  "changeset.applied",
  "changeset.conflicted",
  "changeset.rejected",
  "changeset.undone",
  "job.finished",
] as const;

interface StreamEvent {
  seq: number;
  type: string;
  data: Record<string, unknown>;
}

interface Conflict extends CellConflict {
  row: Row;
  field: string;
}

/** Apply in progress: ChangeSet id -> the edits it carries (TAG-GRID-10). */
interface Inflight {
  job: string;
  behind: string[];
  sent: Record<string, PendingTarget[]>;
}

function albumLabel(row: Row): string {
  const artist = show(row.fields.albumartist ?? row.fields.artist);
  const album = show(row.fields.album) || row.album;
  return artist ? `${artist} - ${album}` : album;
}

function columnsFor(profile: ProfileSummary | undefined, scope: Scope): string[] {
  return profile?.grid_columns?.[scope] ?? DEFAULT_COLUMNS[scope];
}

export function LibraryBrowse({
  profile,
  summary,
  query,
  scope,
  onQueryChange,
  onScopeChange,
}: {
  profile: string;
  summary: ProfileSummary | undefined;
  query: string;
  scope: Scope;
  onQueryChange: (next: string) => void;
  onScopeChange: (next: Scope) => void;
}) {
  const queryClient = useQueryClient();
  const navigate = useNavigate();
  const [debouncedQuery] = useDebouncedValue(query, GRID_DELAY_MS);
  const [submitted, setSubmitted] = useState<{ typed: string; value: string } | null>(null);
  const typedQuery =
    submitted !== null && submitted.typed === query ? submitted.value : debouncedQuery;
  const [letters, setLetters] = useState<LetterSelection | null>(null);
  const skipWords = summary?.letter_bar?.skip_words ?? DEFAULT_SKIP_WORDS;
  const letterQuery = letterTerm(letters, skipWords);
  // What every request uses: the typed query AND the letter bar (LIBRARY-HUB-13).
  const activeQuery = withLetters(typedQuery, letterQuery);
  const [pageSize, setPageSize] = useState<number>(DEFAULT_PAGE_SIZE);
  const pageKey = `${activeQuery}\u0000${scope}\u0000${String(pageSize)}`;
  const [pageState, setPageState] = useState<{ key: string; offset: number }>({
    key: pageKey,
    offset: 0,
  });
  const offset = pageState.key === pageKey ? pageState.offset : 0;
  const setOffset = (next: number) => {
    setPageState({ key: pageKey, offset: Math.max(0, next) });
  };
  const [order] = useState(() => new RequestOrder("grid"));
  const [editedPrefs, setEditedPrefs] = useState<Partial<Record<Scope, ColumnPrefs>>>({});
  const prefs = useMemo(
    () => ({
      album: editedPrefs.album ?? loadPrefs(profile, "album", columnsFor(summary, "album")),
      item: editedPrefs.item ?? loadPrefs(profile, "item", columnsFor(summary, "item")),
    }),
    [profile, summary, editedPrefs],
  );
  const columns = useMemo(
    () => ({ album: prefs.album.columns, item: prefs.item.columns }),
    [prefs],
  );
  const widths = useMemo(
    () => ({ album: { [ART_COLUMN]: ART_WIDTH, ...prefs.album.widths }, item: prefs.item.widths }),
    [prefs],
  );
  const resize = useCallback(
    (s: Scope, field: string, width: number) => {
      setEditedPrefs((p) => {
        const previous = p[s] ?? prefs[s];
        return { ...p, [s]: { ...previous, widths: { ...previous.widths, [field]: width } } };
      });
    },
    [prefs],
  );
  const [expanded, setExpanded] = useState<Set<string>>(new Set());
  const [loadedItems, setLoadedItems] = useState<Record<string, ItemSnapshot[]>>({});
  const [loadingItems, setLoadingItems] = useState<Set<string>>(new Set());
  const itemLoads = useRef(new Map<string, AbortController>());
  const [extraItemFields, setExtraItemFields] = useState<string[]>([]);
  const [artVersion, setArtVersion] = useState(0);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [pending, setPending] = useState<Pending>({});
  const [conflicts, setConflicts] = useState<Conflict[]>([]);
  const [failures, setFailures] = useState<Map<string, string>>(new Map());
  const [inflight, setInflight] = useState<Inflight[]>([]);
  const [notice, setNotice] = useState<{ color: string; text: string } | null>(null);
  const flights = useRef<Inflight[]>([]);
  const undoJobs = useRef<Record<string, string>>({});
  const opJobs = useRef<Record<string, "remove" | "promote">>({});
  const orphans = useRef<StreamEvent[]>([]);
  const [undoResults, setUndoResults] = useState<Record<string, UndoResult>>({});
  const [bulk, setBulk] = useState<"set" | "delete" | null>(null);
  const [saveQueryOpen, setSaveQueryOpen] = useState(false);
  const [removeOpen, setRemoveOpen] = useState(false);
  const [deleteFiles, setDeleteFiles] = useState(false);
  const [promoteOpen, setPromoteOpen] = useState(false);
  const [promoteTarget, setPromoteTarget] = useState<string | null>(null);
  const [promoteRemove, setPromoteRemove] = useState(false);
  const [runActionOpen, setRunActionOpen] = useState(false);
  const [runAll, setRunAll] = useState(false);
  // "Select all N matching" holds for one query and scope only (LIBRARY-HUB-15).
  const [allMatchingKey, setAllMatchingKey] = useState<string | null>(null);

  const library = useQuery({
    queryKey: ["library", profile, activeQuery, scope, pageSize, offset],
    placeholderData: keepPreviousData,
    retry: false,
    queryFn: async ({ signal }) =>
      ok(
        await api.GET("/api/profiles/{profile}/library", {
          params: {
            path: { profile },
            query: {
              query: activeQuery,
              scope,
              limit: pageSize,
              offset,
              include_items: scope === "item",
              include_art_hash: false,
              client: order.client,
              seq: order.next(),
            },
          },
          signal,
        }),
      ),
  });

  const config = useQuery({
    queryKey: ["library-config", profile],
    retry: false,
    queryFn: async ({ signal }) =>
      ok(
        await api.GET("/api/profiles/{profile}/library/config", {
          params: { path: { profile } },
          signal,
        }),
      ),
  });

  const promoteTargets = useQuery({
    queryKey: ["promote-targets", profile],
    retry: false,
    queryFn: async ({ signal }) =>
      ok(
        await api.GET("/api/profiles/{profile}/library/promote-targets", {
          params: { path: { profile } },
          signal,
        }),
      ),
  });

  const scripts = useQuery({
    queryKey: ["scripts", profile],
    enabled: runActionOpen,
    retry: false,
    queryFn: async ({ signal }) =>
      ok(
        await api.GET("/api/profiles/{profile}/scripts", {
          params: { path: { profile } },
          signal,
        }),
      ),
  });

  // Merge lazy-loaded items into album snapshots returned with include_items=false.
  const albums = useMemo<AlbumSnapshot[]>(() => {
    const raw = library.data?.albums ?? [];
    if (scope === "item") return raw;
    return raw.map((a) => {
      if ((a.items ?? []).length > 0) return a;
      const lazy = loadedItems[a.id];
      return lazy !== undefined ? { ...a, items: lazy } : a;
    });
  }, [library.data, loadedItems, scope]);

  const itemCounts = useMemo(() => library.data?.item_counts ?? {}, [library.data?.item_counts]);
  const lists = useMemo(() => listFields(albums), [albums]);
  const rows = useMemo(() => {
    const out = new Map<string, Row>();
    for (const a of albums) {
      if (scope === "album") out.set(albumRow(a).key, albumRow(a));
      for (const i of a.items ?? []) out.set(itemRow(a, i).key, itemRow(a, i));
    }
    return out;
  }, [albums, scope]);

  const busy = useMemo(
    () =>
      new Set(
        inflight.flatMap((f) =>
          Object.values(f.sent).flatMap((ts) => ts.map((t) => `${t.target.scope}:${t.target.id}`)),
        ),
      ),
    [inflight],
  );

  const loadAlbumItems = useCallback(
    async (albumId: string) => {
      itemLoads.current.get(albumId)?.abort();
      const request = new AbortController();
      itemLoads.current.set(albumId, request);
      setLoadingItems((prev) => new Set(prev).add(albumId));
      try {
        const page = ok(
          await api.GET("/api/profiles/{profile}/library", {
            signal: request.signal,
            params: {
              path: { profile },
              query: {
                album: albumId,
                scope: "album",
                include_items: true,
                include_art_hash: false,
              },
            },
          }),
        );
        if (request.signal.aborted) return;
        const found = page.albums.find((a) => a.id === albumId);
        setLoadedItems((prev) => ({ ...prev, [albumId]: found?.items ?? [] }));
        if (page.item_fields.length > 0) {
          setExtraItemFields((prev) => [...new Set([...prev, ...page.item_fields])]);
        }
      } catch (err) {
        if (!request.signal.aborted) {
          setNotice({
            color: "red",
            text: `Could not load tracks: ${err instanceof Error ? err.message : String(err)}`,
          });
        }
      } finally {
        if (itemLoads.current.get(albumId) === request) {
          itemLoads.current.delete(albumId);
          setLoadingItems((prev) => {
            const next = new Set(prev);
            next.delete(albumId);
            return next;
          });
        }
      }
    },
    [profile],
  );

  const toggleExpanded = useCallback(
    (id: string) => {
      const opening = !expanded.has(id);
      setExpanded((e) => {
        const next = new Set(e);
        if (next.has(id)) next.delete(id);
        else next.add(id);
        return next;
      });
      if (opening) {
        const found = albums.find((a) => a.id === id);
        if (
          found !== undefined &&
          (found.items ?? []).length === 0 &&
          loadedItems[id] === undefined &&
          !loadingItems.has(id)
        ) {
          void loadAlbumItems(id);
        }
      }
    },
    [albums, expanded, loadAlbumItems, loadedItems, loadingItems],
  );

  const selectRows = useCallback((changed: Row[], on: boolean) => {
    setSelected((sel) => {
      const next = new Set(sel);
      for (const r of changed) {
        if (on) next.add(r.key);
        else next.delete(r.key);
      }
      return next;
    });
  }, []);

  // -- check (TAG-GRID-7) -----------------------------------------------------------
  const request = useMemo(() => toRequest(pending), [pending]);
  const [debouncedRequest] = useDebouncedValue(request, GRID_DELAY_MS);
  const check = useQuery({
    queryKey: ["check", profile, debouncedRequest],
    enabled: debouncedRequest.length > 0,
    retry: false,
    queryFn: async ({ signal }) =>
      ok(
        await api.POST("/api/profiles/{profile}/changes/check", {
          params: { path: { profile } },
          body: { targets: debouncedRequest },
          signal,
        }),
      ),
  });
  const checked = check.data !== undefined && debouncedRequest === request && !check.isFetching;
  const problems = useMemo(
    () => (checked ? problemsByCell(check.data.problems) : new Map<string, string>()),
    [checked, check.data],
  );

  // -- apply (TAG-GRID-8, -13) --------------------------------------------------------
  const apply = useMutation({
    mutationFn: async (targets: PendingTarget[]) =>
      ok(
        await api.POST("/api/profiles/{profile}/changes", {
          params: { path: { profile } },
          body: { targets: toRequest(Object.fromEntries(targets.map((t) => [key(t), t]))) },
        }),
      ),
    onSuccess: (created, targets) => {
      const byAlbum = new Map<string, PendingTarget[]>();
      for (const t of targets) byAlbum.set(t.album, [...(byAlbum.get(t.album) ?? []), t]);
      const groups = [...byAlbum.values()];
      const sent: Record<string, PendingTarget[]> = {};
      created.changesets.forEach((id, n) => {
        sent[id] = groups[n] ?? [];
      });
      setFlights([
        ...flights.current,
        { job: created.job_id, behind: created.queued_behind, sent },
      ]);
      setNotice(null);
      const done = new Set(targets.map(key));
      setPending((p) => Object.fromEntries(Object.entries(p).filter(([k]) => !done.has(k))));
      replayOrphans();
    },
    onError: (err) => {
      setNotice({ color: "red", text: err.message });
    },
  });

  const saveQueries = useMutation({
    mutationFn: async (next: NonNullable<typeof config.data>["saved_queries"]) =>
      ok(
        await api.PUT("/api/profiles/{profile}/library/saved-queries", {
          params: { path: { profile } },
          body: { saved_queries: next },
        }),
      ),
    onSuccess: async () => {
      setSaveQueryOpen(false);
      await queryClient.invalidateQueries({ queryKey: ["library-config", profile] });
      setNotice({ color: "green", text: "Saved query." });
    },
    onError: (err) => {
      setNotice({ color: "red", text: err.message });
    },
  });

  const removeMutation = useMutation({
    mutationFn: async (payload: { album_ids: string[]; delete_files: boolean }) =>
      ok(
        await api.POST("/api/profiles/{profile}/library/remove", {
          params: { path: { profile } },
          body: payload,
        }),
      ),
    onSuccess: (queued) => {
      opJobs.current[queued.job_id] = "remove";
      setRemoveOpen(false);
      setDeleteFiles(false);
      setSelected(new Set());
      setNotice({ color: "blue", text: "Removing selected albums…" });
      replayOrphans();
    },
    onError: (err) => {
      setNotice({ color: "red", text: err.message });
    },
  });

  const promoteMutation = useMutation({
    mutationFn: async (payload: {
      album_ids: string[];
      target_profile: string;
      target_folder: string;
      remove_source: boolean;
    }) =>
      ok(
        await api.POST("/api/profiles/{profile}/library/promote", {
          params: { path: { profile } },
          body: payload,
        }),
      ),
    onSuccess: (queued) => {
      opJobs.current[queued.job_id] = "promote";
      setPromoteOpen(false);
      setPromoteRemove(false);
      setSelected(new Set());
      setNotice({ color: "blue", text: "Copying albums to target inbox…" });
      replayOrphans();
    },
    onError: (err) => {
      setNotice({ color: "red", text: err.message });
    },
  });

  // LIBRARY-HUB-14: the first RUN_LIMIT matches, or every match.
  const runTake = runAll ? { all: true, limit: null } : { all: false, limit: RUN_LIMIT };

  const bulkEdit = useMutation({
    mutationFn: async (input: { mode: "set" | "delete"; field: string; value: string }) =>
      ok(
        await api.POST("/api/profiles/{profile}/library/bulk-edit", {
          params: { path: { profile } },
          body: {
            query: activeQuery,
            scope,
            set:
              input.mode === "set"
                ? {
                    [input.field]: lists.has(input.field)
                      ? input.value === ""
                        ? []
                        : [input.value]
                      : input.value,
                  }
                : null,
            delete: input.mode === "delete" ? [input.field] : null,
          },
        }),
      ),
    onSuccess: async (created) => {
      setSelected(new Set());
      await navigate(withProfile(`/runs/${created.id}`, profile));
    },
    onError: (err) => {
      setNotice({ color: "red", text: err.message });
    },
  });

  const runScriptMutation = useMutation({
    mutationFn: async (name: string) =>
      ok(
        await api.POST("/api/profiles/{profile}/scripts/{name}/run-on-library", {
          params: { path: { profile, name } },
          body: { query: activeQuery, ...runTake },
        }),
      ),
    onSuccess: async (created) => {
      setRunActionOpen(false);
      await navigate(withProfile(`/runs/${created.id}`, profile));
    },
    onError: (err) => {
      setNotice({ color: "red", text: err.message });
    },
  });

  const runQuickAction = useMutation({
    mutationFn: async (kind: "move" | "covers") =>
      ok(
        await api.POST("/api/profiles/{profile}/library/actions/run", {
          params: { path: { profile } },
          body: {
            kind,
            query: activeQuery,
            ...runTake,
            dry_run: false,
            no_move: true,
            apply_auto: false,
            confirm: false,
          },
        }),
      ),
    onSuccess: async (created) => {
      setRunActionOpen(false);
      await navigate(withProfile(`/runs/${created.id}`, profile));
    },
    onError: (err) => {
      setNotice({ color: "red", text: err.message });
    },
  });

  // -- outcomes from the profile stream (TAG-GRID-9, -10, -11, LIBRARY-HUB-8, -9) ------
  const setFlights = (next: Inflight[]) => {
    flights.current = next;
    setInflight(next);
  };
  const sentFor = (changesetId: string): PendingTarget[] | undefined =>
    flights.current.find((f) => changesetId in f.sent)?.sent[changesetId];
  const settle = (changesetId: string): PendingTarget[] => {
    const found = sentFor(changesetId) ?? [];
    setFlights(
      flights.current.map((f) => {
        if (!(changesetId in f.sent)) return f;
        return { ...f, sent: omit(f.sent, changesetId), behind: [] };
      }),
    );
    return found;
  };
  const restore = (targets: PendingTarget[]) => {
    if (targets.length === 0) return;
    setPending((p) => ({ ...p, ...Object.fromEntries(targets.map((t) => [key(t), t])) }));
  };

  const handle = (event: StreamEvent): boolean => {
    const d = event.data;
    const id = typeof d.changeset_id === "string" ? d.changeset_id : "";
    if (event.type === "changeset.applied" && sentFor(id) !== undefined) {
      settle(id);
      const failed = (d.write_failures ?? []) as { target: string; path: string; error: string }[];
      if (failed.length > 0) {
        setFailures((m) => {
          const next = new Map(m);
          for (const f of failed) next.set(labelKey(f.target), `tags not written: ${f.error}`);
          return next;
        });
      }
      return true;
    }
    if (event.type === "changeset.conflicted" && sentFor(id) !== undefined) {
      const sent = settle(id);
      const found = (d.conflicts ?? []) as { target: string; field: string; current: FieldValue }[];
      setConflicts((all) => [
        ...all,
        ...found.flatMap((c) => {
          const t = sent.find((x) => key(x) === labelKey(c.target));
          const wanted = t?.changes[c.field];
          if (t === undefined || wanted === undefined) return [];
          const row = rows.get(key(t)) ?? {
            key: key(t),
            target: t.target,
            album: t.album,
            fields: {},
          };
          return [{ row, field: c.field, current: c.current, wanted }];
        }),
      ]);
      return true;
    }
    if (event.type === "changeset.rejected" && sentFor(id) !== undefined) {
      restore(settle(id));
      const why = ((d.problems ?? []) as string[]).join("; ");
      setNotice({ color: "red", text: `Some edits were refused and are pending again: ${why}` });
      return true;
    }
    if (event.type !== "job.finished") return false;
    const job = typeof d.job_id === "string" ? d.job_id : "";
    const mine = flights.current.find((f) => f.job === job);
    if (mine !== undefined) {
      const left = Object.values(mine.sent).flat();
      setFlights(flights.current.filter((f) => f.job !== job));
      restore(left);
      if (d.state === "failed") {
        setNotice({ color: "red", text: `Applying failed: ${text(d.error)}` });
      } else if (left.length === 0) {
        setNotice({ color: "green", text: "Edits applied." });
      }
      return true;
    }
    const undone = undoJobs.current[job];
    if (undone !== undefined) {
      undoJobs.current = omit(undoJobs.current, job);
      setUndoResults((r) => ({ ...r, [undone]: undoResult(d) }));
      return true;
    }
    const op = opJobs.current[job];
    if (op !== undefined) {
      opJobs.current = omit(opJobs.current, job);
      if (d.state === "failed") {
        setNotice({
          color: "red",
          text: `${op === "remove" ? "Remove" : "Promote"} failed: ${text(d.error)}`,
        });
      } else {
        setNotice({
          color: "green",
          text: op === "remove" ? "Albums removed from library." : "Albums copied to target inbox.",
        });
      }
      return true;
    }
    return false;
  };
  const replayOrphans = () => {
    orphans.current = orphans.current.filter((e) => !handle(e));
  };
  const onEvent = (type: string, data: StreamEvent) => {
    const event = data.type === type ? data : { ...data, type };
    const recentKey = ["recent-edits", profile];
    const refreshed = queryClient.invalidateQueries({ queryKey: recentKey });
    const applied = type === "changeset.applied" || type === "changeset.undone";
    const result = event.data.result as { removed?: unknown } | null | undefined;
    const removed =
      type === "job.finished" && Array.isArray(result?.removed)
        ? result.removed.filter((id): id is string => typeof id === "string")
        : [];
    if (applied || removed.length > 0) {
      void queryClient.invalidateQueries({ queryKey: ["library", profile] });
      void queryClient.invalidateQueries({ queryKey: ["library-stats", profile] });
      const id = event.data.changeset_id;
      const sent = typeof id === "string" ? sentFor(id) : undefined;
      void refreshed.then(() => {
        // Profile events identify the ChangeSet. Recent edits carry its targets and fields.
        const change = queryClient
          .getQueryData<components["schemas"]["ManualEdit"][]>(recentKey)
          ?.find((edit) => edit.changeset.id === id)?.changeset;
        const affected = new Set([...removed, ...(sent ?? []).map((target) => target.album)]);
        if (typeof event.data.album_id === "string") affected.add(event.data.album_id);
        for (const { target } of change?.targets ?? []) {
          const album =
            target.scope === "album"
              ? target.id
              : (rows.get(rowKey(target))?.album ??
                Object.entries(loadedItems).find(([, items]) =>
                  items.some((item) => item.id === target.id),
                )?.[0]);
          if (album !== undefined) affected.add(album);
        }
        if (
          sent?.some((target) => "art_sha256" in target.changes) ||
          change?.targets.some((target) =>
            target.changes.some((field) => field.field === "art_sha256"),
          )
        ) {
          setArtVersion((version) => version + 1);
        }
        if (affected.size === 0) return;
        setLoadedItems((previous) => {
          if (![...affected].some((album) => album in previous)) return previous;
          return Object.fromEntries(
            Object.entries(previous).filter(([album]) => !affected.has(album)),
          );
        });
        for (const album of affected) {
          if (removed.includes(album)) itemLoads.current.get(album)?.abort();
          else if (scope === "album" && expanded.has(album)) void loadAlbumItems(album);
        }
      });
    }
    if (!handle(event)) orphans.current = [...orphans.current, event].slice(-200);
  };
  useProfileEventListener<StreamEvent>(profile, {
    types: STREAM_EVENTS,
    onEvent,
  });

  // -- columns (TAG-GRID-3) ----------------------------------------------------------
  useEffect(() => {
    // Wait for profile defaults before persisting columns the user hasn't edited.
    if (summary !== undefined || editedPrefs.album !== undefined)
      savePrefs(profile, "album", prefs.album);
    if (summary !== undefined || editedPrefs.item !== undefined)
      savePrefs(profile, "item", prefs.item);
  }, [profile, prefs, summary, editedPrefs]);
  const seen = (s: Scope) =>
    s === "album"
      ? (library.data?.album_fields ?? [])
      : [...new Set([...(library.data?.item_fields ?? []), ...extraItemFields])];
  const choices = (s: Scope) =>
    [...new Set([...prefs[s].columns, ...seen(s), ...(s === "album" ? [ART_COLUMN] : [])])].sort();
  const [coverRow, setCoverRow] = useState<Row | null>(null);

  // -- edits ---------------------------------------------------------------------------
  const edit = useCallback((row: Row, field: string, e: Edit | null) => {
    setPending((p) => withEdit(p, row, field, e));
    setConflicts((all) => all.filter((c) => !(c.row.key === row.key && c.field === field)));
  }, []);
  const selectedRows = [...selected].flatMap((k) => {
    const r = rows.get(k);
    return r === undefined ? [] : [r];
  });
  const selectedAlbumIds = [...new Set(selectedRows.map((r) => r.album))];
  const matchKey = `${activeQuery}\u0000${scope}`;
  // The rows the grid's "Select all" ticks: the current scope's only.
  const pageKeys = [...rows.values()].filter((r) => r.target.scope === scope).map((r) => r.key);
  const pageAllSelected = pageKeys.length > 0 && pageKeys.every((k) => selected.has(k));
  const allMatching = pageAllSelected && allMatchingKey === matchKey;
  const conflictCells = useMemo(
    () => new Map(conflicts.map((c) => [cellKey(c.row.key, c.field), c])),
    [conflicts],
  );
  const pendingCount = request.reduce((n, t) => n + t.changes.length, 0);
  const canApply =
    pendingCount > 0 && checked && check.data.problems.length === 0 && !apply.isPending;
  const behind = inflight.flatMap((f) => f.behind);
  const scriptLink = `${withProfile("/scripts", profile)}&query=${encodeURIComponent(withLetters(query, letterQuery))}`;
  const matched = library.data?.matched ?? albums.length;
  const startIndex = albums.length === 0 ? 0 : offset + 1;
  const endIndex = offset + albums.length;
  const hasPrev = offset > 0;
  const hasNext = Boolean(library.data?.truncated);
  const targets = promoteTargets.data ?? [];
  const enabledScripts = (scripts.data ?? []).filter((s) => s.run_on_library && s.valid);

  return (
    <Stack>
      <Group justify="flex-end">
        <Anchor component={Link} to={scriptLink} data-testid="script-link" size="sm">
          Preview a script on these
        </Anchor>
      </Group>
      <Grid>
        <Grid.Col span={{ base: 12, lg: 9 }}>
          <Stack>
            <Group align="end" gap="xs">
              <TextInput
                style={{ flex: 1 }}
                label={
                  <>
                    Albums or items matching a <BeetsTerm concept="query">beets query</BeetsTerm>{" "}
                    (empty: the whole library)
                  </>
                }
                placeholder="albumartist:Beatles year:1965..1970"
                aria-label="Query"
                value={query}
                onChange={(e) => {
                  onQueryChange(e.currentTarget.value);
                }}
                onKeyDown={(e) => {
                  if (e.key === "Enter") {
                    setSubmitted({ typed: query, value: query });
                  }
                }}
              />
              <Button
                variant="default"
                onClick={() => {
                  setSubmitted({ typed: query, value: query });
                }}
              >
                Search
              </Button>
              <Button
                variant="subtle"
                onClick={() => {
                  setSaveQueryOpen(true);
                }}
              >
                Save…
              </Button>
              <SegmentedControl
                aria-label="Scope"
                value={scope}
                onChange={(v) => {
                  onScopeChange(v === "item" ? "item" : "album");
                  setSelected(new Set());
                }}
                data={[
                  { value: "album", label: "Albums" },
                  { value: "item", label: "Items" },
                ]}
              />
            </Group>
            <Group gap={4} role="toolbar" aria-label="Album artist initial">
              {[OTHER, ...LETTERS].map((l) => {
                const on = letters !== null && covered(letters).includes(l);
                return (
                  <Button
                    key={l}
                    size="compact-xs"
                    variant={on ? "filled" : "subtle"}
                    aria-pressed={on}
                    title={
                      l === OTHER ? "Digits, symbols, other scripts" : "Shift-click for a range"
                    }
                    onClick={(e) => {
                      setLetters((prev) =>
                        e.shiftKey && prev !== null && l !== OTHER && prev.from !== OTHER
                          ? { from: prev.from, to: l }
                          : { from: l, to: l },
                      );
                    }}
                  >
                    {l}
                  </Button>
                );
              })}
              <Button
                size="compact-xs"
                variant="default"
                disabled={letters === null}
                onClick={() => {
                  setLetters(null);
                }}
              >
                Clear
              </Button>
            </Group>
            <Group align="end">
              {(["album", "item"] as const)
                .filter((s) => s === scope || (scope === "album" && expanded.size > 0))
                .map((s) => (
                  <MultiSelect
                    key={s}
                    style={{ flex: 1 }}
                    label={s === "album" ? "Album columns" : "Item columns"}
                    data={choices(s)}
                    value={prefs[s].columns}
                    onChange={(columns) => {
                      setEditedPrefs((p) => ({ ...p, [s]: { ...(p[s] ?? prefs[s]), columns } }));
                    }}
                    searchable
                  />
                ))}
            </Group>
            {library.error &&
              !(library.error instanceof ApiError && library.error.code === "superseded") && (
                <Alert color="red" data-testid="library-error">
                  {library.error.message}
                </Alert>
              )}
            <Group justify="space-between" wrap="wrap" gap="xs">
              <Group gap="xs">
                {library.data !== undefined && (
                  <Text size="sm" data-testid="library-count">
                    {albums.length === 0
                      ? "0 albums"
                      : matched > albums.length
                        ? `Showing ${String(startIndex)}–${String(endIndex)} of ${String(matched)} albums`
                        : `${String(albums.length)} album${albums.length === 1 ? "" : "s"}`}
                  </Text>
                )}
                {library.data?.truncated && (
                  <Badge color="gray" variant="light">
                    more match; paginate or narrow the query
                  </Badge>
                )}
                {library.isFetching && (
                  <Text size="sm" c="dimmed">
                    Loading…
                  </Text>
                )}
              </Group>
              <Group gap="xs">
                <Select
                  aria-label="Page size"
                  size="xs"
                  w={90}
                  value={String(pageSize)}
                  onChange={(v) => {
                    if (v) setPageSize(Number.parseInt(v, 10) || DEFAULT_PAGE_SIZE);
                  }}
                  data={["50", "100", "250", "1000"]}
                />
                <Button
                  size="xs"
                  variant="default"
                  disabled={!hasPrev}
                  onClick={() => {
                    setOffset(offset - pageSize);
                  }}
                >
                  Previous
                </Button>
                <Button
                  size="xs"
                  variant="default"
                  disabled={!hasNext}
                  onClick={() => {
                    setOffset(offset + pageSize);
                  }}
                >
                  Next
                </Button>
              </Group>
            </Group>
            <Group gap="xs" wrap="wrap">
              <Button
                size="xs"
                variant="default"
                disabled={selectedRows.length === 0}
                onClick={() => {
                  setBulk("set");
                }}
              >
                Set field…
              </Button>
              <Button
                size="xs"
                variant="default"
                disabled={selectedRows.length === 0}
                onClick={() => {
                  setBulk("delete");
                }}
              >
                Delete field…
              </Button>
              <Button
                size="xs"
                variant="default"
                onClick={() => {
                  setRunAll(false);
                  setRunActionOpen(true);
                }}
              >
                Run script / action…
              </Button>
              {targets.length > 0 && (
                <Button
                  size="xs"
                  variant="default"
                  disabled={selectedAlbumIds.length === 0 || allMatching}
                  onClick={() => {
                    if (promoteTarget === null && targets[0]) {
                      setPromoteTarget(`${targets[0].profile}\u0000${targets[0].folder}`);
                    }
                    setPromoteOpen(true);
                  }}
                >
                  Promote to profile…
                </Button>
              )}
              <Button
                size="xs"
                variant="subtle"
                color="red"
                disabled={selectedAlbumIds.length === 0 || allMatching}
                onClick={() => {
                  setRemoveOpen(true);
                }}
              >
                Remove…
              </Button>
              <Text size="xs" c="dimmed">
                {allMatching
                  ? `all ${String(matched)} matching selected`
                  : `${String(selectedRows.length)} selected`}
              </Text>
            </Group>
            {pageAllSelected && matched > pageKeys.length && (
              <Alert color={allMatching ? "blue" : "gray"} p="xs" data-testid="select-all-matching">
                <Group gap="xs">
                  {allMatching ? (
                    <Text size="sm">
                      All {matched} matching are selected. Set field / Delete field will start a run
                      whose changes wait in review; Promote and Remove act on ticked rows only.
                    </Text>
                  ) : (
                    <Text size="sm">All {pageKeys.length} on this page are selected.</Text>
                  )}
                  <Button
                    size="compact-xs"
                    variant="subtle"
                    onClick={() => {
                      if (allMatching) {
                        setAllMatchingKey(null);
                        setSelected(new Set());
                      } else {
                        setAllMatchingKey(matchKey);
                      }
                    }}
                  >
                    {allMatching ? "Clear selection" : `Select all ${String(matched)} matching`}
                  </Button>
                </Group>
              </Alert>
            )}
            <TagGrid
              albums={albums}
              scope={scope}
              columns={columns}
              widths={widths}
              profile={profile}
              artVersion={artVersion}
              itemCounts={itemCounts}
              loadingItems={loadingItems}
              kinds={library.data?.field_kinds}
              fileTags={library.data?.file_tags}
              onChangeCover={setCoverRow}
              defaultWidth={DEFAULT_WIDTH}
              onResize={resize}
              expanded={expanded}
              onToggle={toggleExpanded}
              selected={selected}
              onSelect={selectRows}
              pending={pending}
              problems={problems}
              conflicts={conflictCells}
              failures={failures}
              busy={busy}
              lists={lists}
              onEdit={edit}
            />
          </Stack>
        </Grid.Col>
        <Grid.Col span={{ base: 12, lg: 3 }}>
          <Stack>
            <PendingPanel
              count={pendingCount}
              checking={pendingCount > 0 && !checked}
              problems={checked ? check.data.problems.length : 0}
              checkError={check.error?.message ?? null}
              canApply={canApply}
              applying={apply.isPending}
              onApply={() => {
                apply.mutate(Object.values(pending));
              }}
              onDiscard={() => {
                setPending({});
              }}
            />
            {behind.length > 0 && (
              <Alert color="blue" data-testid="queued" title="Queued">
                Your edits wait for{" "}
                {behind.map((run, n) => (
                  <span key={run}>
                    {n > 0 && ", "}
                    <Anchor component={Link} to={withProfile(`/runs/${run}`, profile)}>
                      run {run.slice(-6)}
                    </Anchor>
                  </span>
                ))}{" "}
                to finish; they apply right after.
              </Alert>
            )}
            {inflight.length > 0 && behind.length === 0 && (
              <Text size="sm" c="dimmed" data-testid="applying">
                Applying…
              </Text>
            )}
            {notice && (
              <Alert
                color={notice.color}
                data-testid="notice"
                withCloseButton
                onClose={() => {
                  setNotice(null);
                }}
              >
                {notice.text}
              </Alert>
            )}
            {conflicts.length > 0 && (
              <Alert color="orange" title="Changed since you loaded it" data-testid="conflicts">
                <Stack gap="xs">
                  {conflicts.map((c) => (
                    <Stack key={cellKey(c.row.key, c.field)} gap={4} data-testid="conflict">
                      <Text size="sm">
                        <code>{c.field}</code> of {c.row.key}: now{" "}
                        <b>{String(c.current ?? "(none)")}</b>
                      </Text>
                      <Group gap="xs">
                        <Button
                          size="xs"
                          variant="light"
                          onClick={() => {
                            const row: Row = {
                              ...c.row,
                              fields: { ...c.row.fields, [c.field]: c.current },
                            };
                            edit(row, c.field, { ...c.wanted, old: c.current });
                          }}
                        >
                          Apply on top
                        </Button>
                        <Button
                          size="xs"
                          variant="subtle"
                          onClick={() => {
                            setConflicts((all) => all.filter((x) => x !== c));
                          }}
                        >
                          Discard
                        </Button>
                      </Group>
                    </Stack>
                  ))}
                </Stack>
              </Alert>
            )}
            <RecentEdits
              profile={profile}
              results={undoResults}
              onUndo={async (changesetId, journalId) => {
                const r = await api.POST("/api/profiles/{profile}/journal/{entry_id}/undo", {
                  params: { path: { profile, entry_id: journalId } },
                });
                if (!r.response.ok) {
                  const e = new ApiError(r.response.status, r.error);
                  setUndoResults((u) => ({ ...u, [changesetId]: { ok: false, text: e.message } }));
                  return;
                }
                const { job_id } = ok(r);
                undoJobs.current[job_id] = changesetId;
                setUndoResults((u) => ({ ...u, [changesetId]: { ok: true, text: "Undoing…" } }));
                replayOrphans();
              }}
            />
          </Stack>
        </Grid.Col>
      </Grid>

      <Modal
        opened={coverRow !== null}
        onClose={() => {
          setCoverRow(null);
        }}
        title="Change cover"
        size="90%"
      >
        {coverRow !== null && (
          <CoverPicker
            profile={profile}
            mode={{ kind: "album", albumId: coverRow.album, label: albumLabel(coverRow) }}
          />
        )}
      </Modal>

      <BulkEdit
        mode={bulk}
        fields={choices(scope === "album" ? "album" : "item").filter((f) => f !== ART_COLUMN)}
        matching={allMatching ? matched : null}
        onClose={() => {
          setBulk(null);
        }}
        onApply={(field, value) => {
          if (allMatching && bulk !== null) {
            bulkEdit.mutate({ mode: bulk, field, value });
            setBulk(null);
            return;
          }
          setPending((p) =>
            selectedRows.reduce(
              (acc, row) =>
                withEdit(
                  acc,
                  row,
                  field,
                  bulk === "delete" ? deleteEdit(row, field) : setEdit(row, field, value, lists),
                ),
              p,
            ),
          );
          setBulk(null);
        }}
      />

      <SaveQueryModal
        key={`save:${query}:${letterQuery}:${scope}`}
        opened={saveQueryOpen}
        initialQuery={withLetters(query, letterQuery)}
        initialScope={scope}
        existing={config.data?.saved_queries ?? []}
        saving={saveQueries.isPending}
        onClose={() => {
          setSaveQueryOpen(false);
        }}
        onSave={(entry) => {
          const prev = config.data?.saved_queries ?? [];
          saveQueries.mutate([...prev.filter((s) => s.name !== entry.name), entry]);
        }}
      />

      <Modal
        opened={removeOpen}
        onClose={() => {
          setRemoveOpen(false);
        }}
        title="Remove albums from library"
      >
        <Stack gap="sm">
          <Text size="sm">
            Remove {selectedAlbumIds.length} album{selectedAlbumIds.length === 1 ? "" : "s"} from
            profile <b>{profile}</b>?
          </Text>
          <Checkbox
            color="red"
            label="Also delete audio files and cover art from disk (cannot be undone)"
            checked={deleteFiles}
            onChange={(e) => {
              setDeleteFiles(e.currentTarget.checked);
            }}
          />
          <Group justify="flex-end">
            <Button
              variant="default"
              onClick={() => {
                setRemoveOpen(false);
              }}
            >
              Cancel
            </Button>
            <Button
              color="red"
              loading={removeMutation.isPending}
              onClick={() => {
                removeMutation.mutate({ album_ids: selectedAlbumIds, delete_files: deleteFiles });
              }}
            >
              {deleteFiles ? "Remove & delete files" : "Remove from DB"}
            </Button>
          </Group>
        </Stack>
      </Modal>

      <Modal
        opened={promoteOpen}
        onClose={() => {
          setPromoteOpen(false);
        }}
        title="Promote albums to another profile"
      >
        <Stack gap="sm">
          <Text size="sm">
            Copy {selectedAlbumIds.length} album folder{selectedAlbumIds.length === 1 ? "" : "s"}{" "}
            into another profile&apos;s watched inbox. Existing folders are never overwritten.
          </Text>
          <Select
            label="Target inbox"
            value={promoteTarget}
            onChange={setPromoteTarget}
            data={targets.map((t) => ({
              value: `${t.profile}\u0000${t.folder}`,
              label: `${t.profile} — ${t.folder}`,
            }))}
          />
          <Checkbox
            label="Remove from this profile and delete source files after a successful copy"
            checked={promoteRemove}
            onChange={(e) => {
              setPromoteRemove(e.currentTarget.checked);
            }}
          />
          <Group justify="flex-end">
            <Button
              variant="default"
              onClick={() => {
                setPromoteOpen(false);
              }}
            >
              Cancel
            </Button>
            <Button
              disabled={promoteTarget === null}
              loading={promoteMutation.isPending}
              onClick={() => {
                if (!promoteTarget) return;
                const [target_profile = "", target_folder = ""] = promoteTarget.split("\u0000");
                promoteMutation.mutate({
                  album_ids: selectedAlbumIds,
                  target_profile,
                  target_folder,
                  remove_source: promoteRemove,
                });
              }}
            >
              Copy to inbox
            </Button>
          </Group>
        </Stack>
      </Modal>

      <Modal
        opened={runActionOpen}
        onClose={() => {
          setRunActionOpen(false);
        }}
        title="Run on matching albums"
      >
        <Stack gap="sm">
          <Text size="sm">
            Query: <code>{activeQuery || "(all albums)"}</code>. Changes wait in review.
          </Text>
          <SegmentedControl
            aria-label="Albums to run on"
            value={runAll ? "all" : "first"}
            onChange={(v) => {
              setRunAll(v === "all");
            }}
            data={[
              { value: "first", label: `First ${String(Math.min(RUN_LIMIT, matched))}` },
              { value: "all", label: `All ${String(matched)} matching` },
            ]}
          />
          <Group gap="xs">
            <Button
              size="xs"
              variant="light"
              loading={runQuickAction.isPending}
              onClick={() => {
                runQuickAction.mutate("move");
              }}
            >
              Move / rename (review)
            </Button>
            <Button
              size="xs"
              variant="light"
              loading={runQuickAction.isPending}
              onClick={() => {
                runQuickAction.mutate("covers");
              }}
            >
              Search covers (review)
            </Button>
          </Group>
          {enabledScripts.length > 0 ? (
            <Stack gap="xs">
              <Text size="xs" c="dimmed">
                Tag scripts enabled for Run on library:
              </Text>
              <Group gap="xs" wrap="wrap">
                {enabledScripts.map((s) => (
                  <Button
                    key={s.name}
                    size="xs"
                    variant="default"
                    loading={runScriptMutation.isPending}
                    onClick={() => {
                      runScriptMutation.mutate(s.name);
                    }}
                  >
                    {s.name}
                  </Button>
                ))}
              </Group>
            </Stack>
          ) : (
            <Text size="xs" c="dimmed">
              No tag scripts are switched on for Run on library yet (enable them on the Scripts
              page).
            </Text>
          )}
        </Stack>
      </Modal>
    </Stack>
  );
}

const key = (t: PendingTarget): string => `${t.target.scope}:${t.target.id}`;

const text = (value: unknown): string => (typeof value === "string" ? value : "");

function omit<T>(record: Record<string, T>, name: string): Record<string, T> {
  return Object.fromEntries(Object.entries(record).filter(([k]) => k !== name));
}

function undoResult(d: Record<string, unknown>): UndoResult {
  if (d.state === "succeeded") return { ok: true, text: "Undone." };
  const result = (d.result ?? {}) as {
    conflicts?: { target: string; field: string; current: unknown; would_restore: unknown }[];
    problems?: string[];
  };
  const details = [
    ...(result.conflicts ?? []).map(
      (c) =>
        `${c.field} of ${c.target} is now ${JSON.stringify(c.current)}; undo would restore ${JSON.stringify(c.would_restore)}`,
    ),
    ...(result.problems ?? []),
  ];
  const why = details.length > 0 ? details.join("; ") : text(d.error) || "failed";
  return { ok: false, text: `Not undone: ${why}` };
}

function PendingPanel(props: {
  count: number;
  checking: boolean;
  problems: number;
  checkError: string | null;
  canApply: boolean;
  applying: boolean;
  onApply: () => void;
  onDiscard: () => void;
}) {
  if (props.count === 0) {
    return (
      <Text size="sm" c="dimmed">
        Double-click a cell (or press Enter on it) to edit. Edits stay pending until you apply them.
      </Text>
    );
  }
  return (
    <Stack gap="xs" data-testid="pending">
      <Text size="sm">
        {props.count} pending edit{props.count === 1 ? "" : "s"}
      </Text>
      {props.checking && (
        <Text size="xs" c="dimmed">
          Checking…
        </Text>
      )}
      {props.problems > 0 && (
        <Text size="xs" style={{ color: tc("danger") }} data-testid="problems">
          {props.problems} problem{props.problems === 1 ? "" : "s"}: fix or discard the red cells
        </Text>
      )}
      {props.checkError && (
        <Text size="xs" style={{ color: tc("danger") }}>
          {props.checkError}
        </Text>
      )}
      <Group gap="xs">
        <Button
          size="xs"
          disabled={!props.canApply}
          loading={props.applying}
          onClick={props.onApply}
        >
          Apply
        </Button>
        <Button size="xs" variant="default" onClick={props.onDiscard}>
          Discard all
        </Button>
      </Group>
    </Stack>
  );
}

/** "Set field" / "Delete field" on the selected rows (TAG-GRID-6). Values are literal. */
function BulkEdit({
  mode,
  fields,
  matching,
  onClose,
  onApply,
}: {
  mode: "set" | "delete" | null;
  fields: string[];
  /** Every match is selected (LIBRARY-HUB-15): the edit starts a reviewed run on them. */
  matching: number | null;
  onClose: () => void;
  onApply: (field: string, value: string) => void;
}) {
  const [field, setField] = useState("");
  const [value, setValue] = useState("");
  const valid = /^[a-z_][a-z0-9_]*$/.test(field);
  return (
    <Modal
      opened={mode !== null}
      onClose={onClose}
      title={`${mode === "delete" ? "Delete" : "Set"} a field on ${
        matching === null ? "the selected rows" : `all ${String(matching)} matching`
      }`}
    >
      <Stack>
        <Autocomplete
          label="Field"
          data={fields}
          value={field}
          onChange={setField}
          error={field && !valid ? "a beets field name: lowercase letters, digits, _" : undefined}
        />
        {mode === "set" && (
          <TextInput
            label="Value"
            description="Literal text; templates belong in tag scripts"
            value={value}
            onChange={(e) => {
              setValue(e.currentTarget.value);
            }}
          />
        )}
        <Group justify="end">
          <Button variant="default" onClick={onClose}>
            Cancel
          </Button>
          <Button
            disabled={!valid}
            onClick={() => {
              onApply(field, value);
              setField("");
              setValue("");
            }}
          >
            {matching === null ? "Add pending edits" : "Start run (changes wait in review)"}
          </Button>
        </Group>
      </Stack>
    </Modal>
  );
}
