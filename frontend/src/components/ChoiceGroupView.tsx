import {
  Alert,
  Anchor,
  Badge,
  Button,
  Card,
  Checkbox,
  Group,
  Radio,
  Stack,
  Table,
  TagsInput,
  Text,
  TextInput,
} from "@mantine/core";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useContext, useState } from "react";
import { api, ok } from "../api/client";
import { BulkUndoMenu } from "./UndoAlbum";
import { tc } from "../theme";
import type { ChoiceGroupResult, ChoiceReview, QueueItem, VariantChoice } from "../api/types";
import type { SearchLinkQuery } from "../lib/covers";
import { type FieldValue, show } from "../lib/grid";
import { count } from "../lib/review";
import { hint } from "./ChoiceReviewView";
import { DecidedContext } from "./Decided";
import { NoteField } from "./NoteField";
import { SearchLinks } from "./SearchLinks";
import { VariantDetails } from "./VariantDetails";

const CUSTOM = "custom";

/** Choice items of one step grouped by their `group_by` value (F-CHOICE-GROUPS
 * CHOICE-GROUPS-3): one entry per distinct value, ordered by each group's oldest review.
 * Values compare exactly; an empty value is a group of its own (`value: null`), and a
 * review stored `grouped: false` is always alone (CHOICE-GROUPS-15). */
export type ChoiceGroup = { value: string | null; items: QueueItem[] };

export function groupChoices(items: readonly QueueItem[]): ChoiceGroup[] {
  const groups = new Map<string, ChoiceGroup>();
  const sorted = [...items].sort((a, b) => a.created_at.localeCompare(b.created_at));
  for (const item of sorted) {
    const value = item.choice_review?.group_value ?? null;
    // CHOICE-GROUPS-15: an album outside group_when is always a group of one
    const key =
      item.choice_review?.grouped === false
        ? `id:${item.id}`
        : value === null
          ? "\u0000"
          : `v:${value}`;
    const group = groups.get(key) ?? { value, items: [] };
    group.items.push(item);
    groups.set(key, group);
  }
  return [...groups.values()];
}

/** One option of a group card: the union by label of the ticked albums' options
 * (CHOICE-GROUPS-5). */
export type GroupOption = {
  label: string;
  offered: number;
  suggested: number;
  bestRank: number;
  order: number;
  /** Albums it would change nothing for (CHOICE-MEMORY-1, -6a). */
  current: number;
  /** The most it was remembered for any of the albums (CHOICE-MEMORY-5, -6a). */
  remembered: number;
  /** Variant metadata when this is an artist-variant option (ARTIST-VARIANTS-12g). */
  variant: VariantChoice | null;
  /** True if any ticked album has move_problems blocking this option (ARTIST-VARIANTS-12b). */
  blocked: boolean;
};

export function groupOptions(reviews: readonly ChoiceReview[]): {
  options: GroupOption[];
  suggested: string | null;
} {
  const byLabel = new Map<string, GroupOption>();
  for (const r of reviews) {
    const offers = r.options.filter((o) => !o.from_ai);
    offers.forEach((o, rank) => {
      const g = byLabel.get(o.label) ?? {
        label: o.label,
        offered: 0,
        suggested: 0,
        bestRank: rank,
        order: byLabel.size,
        current: 0,
        remembered: 0,
        variant: null,
        blocked: false,
      };
      g.offered += 1;
      if (o.current) g.current += 1;
      g.remembered = Math.max(g.remembered, o.remembered);
      g.bestRank = Math.min(g.bestRank, rank);
      if (o.key === r.suggested) g.suggested += 1;
      if (o.variant != null) {
        if (g.variant == null) {
          g.variant = o.variant;
        } else {
          const existing = g.variant.move_problems ?? [];
          const extra = (o.variant.move_problems ?? []).filter((p) => !existing.includes(p));
          if (extra.length > 0) {
            g.variant = { ...g.variant, move_problems: [...existing, ...extra] };
          }
        }
        if ((o.variant.move_problems ?? []).length > 0) g.blocked = true;
      }
      byLabel.set(o.label, g);
    });
  }
  const options = [...byLabel.values()].sort(
    (a, b) => b.offered - a.offered || a.bestRank - b.bestRank || a.order - b.order,
  );
  let suggested: GroupOption | null = null;
  for (const o of options) if (o.suggested > (suggested?.suggested ?? 0)) suggested = o;
  return { options, suggested: suggested?.label ?? null };
}

/** The label of the option this album suggests on its own, or null (CHOICE-GROUPS-14). */
export function ownSuggestion(r: ChoiceReview): string | null {
  return r.options.find((o) => !o.from_ai && o.key === r.suggested)?.label ?? null;
}

/** CHOICE-GROUPS-14: what to flag on an album's row when its own suggestion isn't the
 * group's preselected option; null when they agree. */
export function suggestionFlag(r: ChoiceReview, group: string | null): string | null {
  const own = ownSuggestion(r);
  if (own === group) return null;
  return own === null ? "no suggestion" : `suggests ${own}`;
}

/** One AI suggestion on a group card, by label: how many ticked albums' AI suggests it, and
 * the values a new one sets (F-CHOICE-MEMORY CHOICE-MEMORY-7). */
export type GroupAISuggestion = {
  label: string;
  albums: number;
  values: Record<string, string[]>;
};

export function groupAI(reviews: readonly ChoiceReview[]): GroupAISuggestion[] {
  const byLabel = new Map<string, GroupAISuggestion>();
  for (const r of reviews) {
    for (const s of r.ai?.suggestions ?? []) {
      const g = byLabel.get(s.label) ?? { label: s.label, albums: 0, values: s.values ?? {} };
      g.albums += 1;
      byLabel.set(s.label, g);
    }
  }
  return [...byLabel.values()].sort((a, b) => b.albums - a.albums);
}

/** CHOICE-MEMORY-6b: each ticked album's own suggestion (its rules or memory, else its AI's
 * first), counted by label, most first; empty when they all agree. */
export function disagreement(reviews: readonly ChoiceReview[]): [string, number][] {
  const counts = new Map<string, number>();
  for (const r of reviews) {
    const own = ownSuggestion(r) ?? r.ai?.suggestions?.[0]?.label ?? null;
    if (own !== null) counts.set(own, (counts.get(own) ?? 0) + 1);
  }
  return counts.size > 1 ? [...counts].sort((a, b) => b[1] - a[1]) : [];
}

const AI = "ai:";

type Decision = "choose" | "skip" | "reject";

/** A group card's search links: only when every review has the same list and artist,
 * filled from that artist alone (SEARCH-LINKS-7). */
export function groupLinks(reviews: readonly ChoiceReview[]): {
  links: ChoiceReview["search_links"];
  query: SearchLinkQuery;
} | null {
  const first = reviews[0];
  if (!first?.link_list || !first.artist || !first.search_links?.length) return null;
  const same = reviews.every((r) => r.link_list === first.link_list && r.artist === first.artist);
  return same ? { links: first.search_links, query: { artist: first.artist, album: "" } } : null;
}

/** A whole group decided at once (CHOICE-GROUPS-4 to -7, -9, -10): the albums with a box
 * each, the options of the ticked ones, custom entry, and one decision sent for the ticked
 * albums. Each album is still decided as if alone; failures stay here, ticked. */
export function ChoiceGroupCard({
  field,
  group,
  onOpen,
  onFailures,
}: {
  field: string;
  group: ChoiceGroup;
  onOpen: (itemId: string) => void;
  /** Albums a decision couldn't decide, reported by the step section: the group may
   * shrink to single cards once the others leave (CHOICE-GROUPS-6). */
  onFailures: (failures: { label: string; reason: string }[]) => void;
}) {
  const queryClient = useQueryClient();
  const markDecided = useContext(DecidedContext);
  // Reviews here when the card first showed start ticked; later ones join unticked and
  // marked "new", so a decision never takes in an album nobody looked at (CHOICE-GROUPS-9).
  const [seen] = useState(() => new Set(group.items.map((i) => i.id)));
  const [unticked, setUnticked] = useState<Set<string>>(() => new Set());
  const [ticked, setTicked] = useState<Set<string>>(() => new Set());
  const isTicked = (id: string) => (seen.has(id) ? !unticked.has(id) : ticked.has(id));
  const toggle = (id: string, on: boolean) => {
    if (seen.has(id)) {
      const next = new Set(unticked);
      if (on) next.delete(id);
      else next.add(id);
      setUnticked(next);
    } else {
      const next = new Set(ticked);
      if (on) next.add(id);
      else next.delete(id);
      setTicked(next);
    }
  };
  const chosen = group.items.filter((i) => isTicked(i.id));
  const reviews = chosen.map((i) => i.choice_review).filter((r): r is ChoiceReview => !!r);
  const { options, suggested } = groupOptions(reviews);
  const custom = (group.items[0]?.choice_review?.custom ?? []).map((c) => ({
    ...c,
    suggestions: c.suggestions ?? [],
  }));
  const learns = group.items.some((i) => i.choice_review?.learn != null);
  const [picked, setPicked] = useState<string | null>(null);
  const validPicked =
    picked !== null &&
    (picked === CUSTOM || picked.startsWith(AI) || options.some((o) => o.label === picked))
      ? picked
      : null;
  const current = validPicked ?? suggested ?? (options.length === 0 && custom.length ? CUSTOM : "");
  const pickedOption = options.find((o) => o.label === current);
  const pickedVariant = pickedOption?.variant ?? null;
  const isRename = pickedVariant?.kind === "rename";
  const renameAlbums = isRename ? (pickedVariant.album_ids?.length ?? 0) : 0;
  const renameMoves = isRename ? (pickedVariant.moves?.length ?? 0) : 0;
  const renameStep = isRename ? (pickedVariant.move_step_id ?? null) : null;
  const [values, setValues] = useState<Record<string, FieldValue>>(() =>
    Object.fromEntries(custom.map((c) => [c.field, c.kind === "list" ? [] : ""])),
  );
  const [note, setNote] = useState("");
  const [failed, setFailed] = useState<Map<string, string>>(() => new Map());
  const show_ = group.items[0]?.choice_review?.shown ?? {};
  const shownFields = Object.keys(show_);
  const aiSuggestions = groupAI(reviews);
  const differ = disagreement(reviews);
  const asksAI = reviews.some((r) => r.ai_input != null);
  const askAI = useMutation({
    mutationFn: async () =>
      ok(
        await api.POST("/api/choices/ai-suggest-group", {
          body: { ids: chosen.slice(0, 50).map((i) => i.id), refresh: false },
        }),
      ),
  });
  /** What "Apply" sends: an AI suggestion is its option when one of the albums offers that
   * label, else its new values (CHOICE-MEMORY-7). */
  const decision = (): { option: string; values: Record<string, FieldValue> | null } => {
    if (!current.startsWith(AI)) {
      return { option: current, values: current === CUSTOM ? values : null };
    }
    const label = current.slice(AI.length);
    const offered = reviews.some((r) => r.options.some((o) => o.label === label));
    const s = aiSuggestions.find((x) => x.label === label);
    return offered ? { option: label, values: null } : { option: CUSTOM, values: s?.values ?? {} };
  };
  const decide = useMutation({
    mutationFn: async (d: Decision) => {
      const picked_ = d === "choose" ? decision() : null;
      return ok(
        await api.POST("/api/choices/decisions", {
          body: {
            ids: chosen.map((i) => i.id),
            decision: d,
            option: picked_?.option ?? null,
            values: picked_?.values ?? null,
            ai_label: d === "choose" && current.startsWith(AI) ? current.slice(AI.length) : null,
            note: note.trim() || null,
          },
        }),
      );
    },
    onSuccess: (res) => {
      const next = new Map<string, string>();
      for (const r of res.results as ChoiceGroupResult[]) {
        if (r.result === "queued" || r.result === "decided") markDecided(r.id, r.job_id);
        else if (r.result === "failed") next.set(r.id, r.reason ?? "failed");
      }
      setFailed(next);
      onFailures(
        [...next].map(([id, reason]) => ({
          label: group.items.find((i) => i.id === id)?.choice_review?.label ?? id,
          reason,
        })),
      );
      void queryClient.invalidateQueries({ queryKey: ["review"] });
    },
  });
  const busy = decide.isPending;
  const name = group.value ?? `(no ${field})`;
  const differing = group.items.filter(
    (i) => i.choice_review && suggestionFlag(i.choice_review, suggested) !== null,
  ).length;
  const links = groupLinks(group.items.flatMap((i) => (i.choice_review ? [i.choice_review] : [])));
  return (
    <Card withBorder data-testid="choice-group" data-group={name}>
      <Stack gap="sm">
        <Group gap="xs">
          <Text fw={500} data-testid="choice-group-name">
            {name}
          </Text>
          <Text size="sm" c="dimmed" data-testid="choice-group-count">
            {count(group.items.length, "album")}, {String(chosen.length)} ticked
          </Text>
          {suggested !== null && differing > 0 && (
            <Text size="sm" style={{ color: tc("warning") }} data-testid="choice-group-differ">
              {differing === 1 ? "1 album suggests" : `${String(differing)} albums suggest`}{" "}
              something else
            </Text>
          )}
          <div style={{ marginLeft: "auto" }}>
            <BulkUndoMenu
              albums={chosen.flatMap((i) =>
                i.choice_review
                  ? [
                      {
                        run_id: i.run_id,
                        album_id: i.choice_review.album_id,
                        label: i.choice_review.album ?? i.choice_review.label,
                      },
                    ]
                  : [],
              )}
            />
          </div>
        </Group>
        {differ.length > 0 && (
          <Alert color="yellow" variant="light" p="xs" data-testid="choice-group-conflict">
            The albums disagree:{" "}
            {differ
              .map(([label, n]) => `${String(n)} ${n === 1 ? "suggests" : "suggest"} ${label}`)
              .join(", ")}
          </Alert>
        )}
        {links && <SearchLinks links={links.links} query={links.query} />}
        <Table withRowBorders verticalSpacing={4} data-testid="choice-group-albums">
          <Table.Tbody>
            {group.items.map((item) => {
              const r = item.choice_review;
              if (!r) return null;
              const isNew = !seen.has(item.id);
              const reason = failed.get(item.id);
              return (
                <Table.Tr key={item.id} data-testid="choice-group-album" data-id={item.id}>
                  <Table.Td w={32}>
                    <Checkbox
                      aria-label={`Include ${r.album ?? r.label}`}
                      checked={isTicked(item.id)}
                      disabled={busy}
                      onChange={(e) => {
                        toggle(item.id, e.currentTarget.checked);
                      }}
                    />
                  </Table.Td>
                  <Table.Td>
                    <Group gap={6}>
                      <Text size="sm">{r.album ?? r.label}</Text>
                      {r.year != null && (
                        <Text size="xs" c="dimmed">
                          {String(r.year)}
                        </Text>
                      )}
                      {suggested !== null && suggestionFlag(r, suggested) !== null && (
                        <Badge
                          size="xs"
                          color="yellow"
                          variant="light"
                          data-testid="choice-group-own-suggestion"
                        >
                          {suggestionFlag(r, suggested)}
                        </Badge>
                      )}
                      {isNew && (
                        <Badge size="xs" variant="light" data-testid="choice-group-new">
                          new
                        </Badge>
                      )}
                      {(r.matched_tracks ?? []).length > 0 && (
                        <Badge size="xs" color="orange" variant="light">
                          {(r.matched_facts ?? []).join(", ") || "matching tracks"}
                        </Badge>
                      )}
                    </Group>
                    {shownFields.map((f) => (
                      <Text key={f} size="xs" c="dimmed">
                        <Text span ff="monospace" size="xs">
                          {f}
                        </Text>{" "}
                        {show(r.shown?.[f] ?? null) || "(empty)"}
                      </Text>
                    ))}
                    {(r.ai?.suggestions ?? []).length > 0 && (
                      <Text size="xs" c="dimmed" data-testid="choice-group-ai">
                        AI suggests: {(r.ai?.suggestions ?? []).map((s) => s.label).join(", ")}
                      </Text>
                    )}
                    {reason !== undefined && (
                      <Text size="xs" c="red" data-testid="choice-group-failed">
                        {reason}
                      </Text>
                    )}
                  </Table.Td>
                  <Table.Td w={120} ta="right">
                    <Anchor
                      size="xs"
                      component="button"
                      onClick={() => {
                        onOpen(item.id);
                      }}
                    >
                      Its own card
                    </Anchor>
                  </Table.Td>
                </Table.Tr>
              );
            })}
          </Table.Tbody>
        </Table>
        <Radio.Group value={current} onChange={setPicked} aria-label="Options for the group">
          <Stack gap="xs">
            {options.map((o) => (
              <div key={o.label} data-testid="choice-group-option">
                <Radio
                  value={o.label}
                  disabled={busy || o.blocked}
                  label={
                    <Group gap="xs">
                      <Text size="sm" fw={500}>
                        {o.label}
                      </Text>
                      {o.variant?.kind === "rename" && (
                        <Badge
                          size="xs"
                          color="yellow"
                          variant="light"
                          data-testid="variant-rename-badge"
                        >
                          {(o.variant.moves?.length ?? 0) > 0
                            ? `renames library · ${String(o.variant.moves?.length ?? 0)} folder(s)`
                            : "renames library"}
                        </Badge>
                      )}
                      {o.label === suggested && (
                        <Badge size="xs" variant="light">
                          suggested
                        </Badge>
                      )}
                      <Text size="xs" c="dimmed">
                        changes {String(o.offered - o.current)} of {String(reviews.length)}
                      </Text>
                      {o.current > 0 && (
                        <Badge
                          size="xs"
                          variant="outline"
                          color="gray"
                          data-testid="choice-current"
                        >
                          current for {String(o.current)}
                        </Badge>
                      )}
                      {o.remembered > 0 && (
                        <Text size="xs" c="dimmed" data-testid="choice-remembered">
                          remembered {String(o.remembered)}
                        </Text>
                      )}
                    </Group>
                  }
                />
                {o.variant && (
                  <Stack gap={0} pl={28}>
                    <VariantDetails variant={o.variant} />
                  </Stack>
                )}
              </div>
            ))}
            {aiSuggestions.length > 0 && (
              <Text size="xs" fw={600} c="dimmed" pt={4}>
                AI suggests
              </Text>
            )}
            {aiSuggestions.map((s) => (
              <div key={s.label} data-testid="choice-group-ai-option">
                <Radio
                  value={AI + s.label}
                  disabled={busy}
                  label={
                    <Group gap="xs">
                      <Text size="sm" fw={500}>
                        {s.label}
                      </Text>
                      <Text size="xs" c="dimmed">
                        {String(s.albums)} of {String(reviews.length)}
                      </Text>
                    </Group>
                  }
                />
              </div>
            ))}
            {custom.length > 0 && (
              <div data-testid="choice-group-custom">
                <Radio
                  value={CUSTOM}
                  disabled={busy}
                  label={
                    <Text size="sm" fw={500}>
                      Custom
                    </Text>
                  }
                />
                {current === CUSTOM && (
                  <Stack gap="xs" pl={28} pt={4}>
                    {custom.map((c) =>
                      c.kind === "list" ? (
                        <TagsInput
                          key={c.field}
                          size="xs"
                          label={c.field}
                          value={
                            Array.isArray(values[c.field]) ? (values[c.field] as string[]) : []
                          }
                          onChange={(next) => {
                            setValues({ ...values, [c.field]: next });
                          }}
                          data={c.suggestions}
                          limit={20}
                          splitChars={[]}
                          acceptValueOnBlur
                          clearable
                          description={hint(c.suggestions, learns)}
                        />
                      ) : (
                        <TextInput
                          key={c.field}
                          size="xs"
                          label={c.field}
                          value={show(values[c.field] ?? null)}
                          onChange={(e) => {
                            setValues({ ...values, [c.field]: e.currentTarget.value });
                          }}
                        />
                      ),
                    )}
                  </Stack>
                )}
              </div>
            )}
          </Stack>
        </Radio.Group>
        {decide.error && <Alert color="red">{decide.error.message}</Alert>}
        {failed.size > 0 && (
          <Alert color="red" data-testid="choice-group-failures">
            {count(failed.size, "album")} could not be decided; they are still ticked.
          </Alert>
        )}
        <NoteField value={note} onChange={setNote} disabled={busy} />
        {isRename && !pickedOption?.blocked && (
          <Alert color="yellow" p="xs" data-testid="variant-rename-warning">
            <Text size="xs">
              Queues a rename of {renameAlbums} existing library album(s)
              {renameMoves > 0
                ? ` and ${String(renameMoves)} folder move(s)`
                : " (no folders move)"}
              {renameStep
                ? ` — runs when accepted at ${renameStep} (queued once for the group).`
                : " — runs when the album's move is accepted (queued once for the group)."}
            </Text>
          </Alert>
        )}
        {askAI.error && <Alert color="red">{askAI.error.message}</Alert>}
        <Group gap="xs" justify="flex-end">
          {asksAI && (
            <Button
              size="xs"
              variant="subtle"
              mr="auto"
              data-testid="choice-group-ask-ai"
              disabled={busy || chosen.length === 0}
              loading={askAI.isPending}
              onClick={() => {
                askAI.mutate();
              }}
            >
              {askAI.isSuccess ? "Asked AI for the group" : "Ask AI for the group"}
            </Button>
          )}
          <Button
            size="xs"
            color={isRename ? "yellow" : undefined}
            disabled={
              busy || current === "" || chosen.length === 0 || Boolean(pickedOption?.blocked)
            }
            loading={busy && decide.variables === "choose"}
            onClick={() => {
              decide.mutate("choose");
            }}
          >
            {isRename
              ? renameStep
                ? `Queue rename of ${String(renameAlbums)} library album(s) at ${renameStep} (${count(chosen.length, "album")})`
                : `Queue rename of ${String(renameAlbums)} library album(s) (${count(chosen.length, "album")})`
              : `Apply to ${count(chosen.length, "album")}`}
          </Button>
          <Button
            size="xs"
            variant="default"
            disabled={busy || chosen.length === 0}
            onClick={() => {
              decide.mutate("skip");
            }}
          >
            Skip {String(chosen.length)}
          </Button>
          <Button
            size="xs"
            variant="light"
            color="red"
            disabled={busy || chosen.length === 0}
            onClick={() => {
              decide.mutate("reject");
            }}
          >
            Reject {String(chosen.length)}
          </Button>
        </Group>
      </Stack>
    </Card>
  );
}
