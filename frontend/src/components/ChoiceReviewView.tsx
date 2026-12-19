import {
  Alert,
  Autocomplete,
  Badge,
  Button,
  Group,
  Radio,
  Stack,
  Table,
  TagsInput,
  Text,
  TextInput,
} from "@mantine/core";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { type ReactNode, useState } from "react";
import { api, ok } from "../api/client";
import type { ChoiceReview } from "../api/types";
import type { SearchLinkQuery } from "../lib/covers";
import { display, type FieldValue, show } from "../lib/grid";
import { AI_PREFIX, AISuggestionsSection } from "./AISuggestions";
import { jobOf, useMarkDecided } from "./Decided";
import { NoteField } from "./NoteField";
import { ReviewQuestion } from "./ReviewQuestion";
import { SearchLinkGroups } from "./SearchLinks";
import { VariantDetails, pairKey } from "./VariantDetails";

const CUSTOM = "custom";

type Body = {
  decision: "choose" | "skip" | "reject";
  option?: string;
  values?: Record<string, FieldValue>;
  known_name?: boolean;
  note?: string;
  ai_suggestion?: number;
  different?: string[][];
};

/** What a choice card's search links fill from: the artist, album and year only
 * (SEARCH-LINKS-4). The album part is the search name the server sends (SEARCH-LINKS-14). */
export function choiceLinkQuery(review: ChoiceReview): SearchLinkQuery {
  return {
    artist: review.artist ?? "",
    album: review.search_album ?? "",
    year: review.year ?? null,
  };
}

/** An album name with its year as `Album (1979)`: the original year, else the release
 * year, else none (TAGS-CHOOSE-4). Reviews stored before original_year fall back to year. */
export function withYear(name: string, review: ChoiceReview): string {
  const year = review.original_year ?? review.year;
  return year == null ? name : `${name} (${String(year)})`;
}

/** Custom starts list fields empty and text fields at their current value (TAGS-CHOOSE-4). */
function initialValues(review: ChoiceReview): Record<string, FieldValue> {
  const out: Record<string, FieldValue> = {};
  for (const c of review.custom ?? [])
    out[c.field] = c.kind === "list" ? [] : show(c.value ?? null);
  return out;
}

/** An album waiting for a choice (S-TAGS-CHOOSE TAGS-CHOOSE-4): each option with a preview
 * of its field changes, the suggestion preselected, and free entry for the custom fields
 * (lists as tag inputs). Values render as text (REVIEW-QUEUE-17). */
export function ChoiceReviewView({ review }: { review: ChoiceReview }) {
  const queryClient = useQueryClient();
  const markDecided = useMarkDecided();
  // Rules the AI named appear with its suggestions, not as rules options (AI-SUGGEST-13).
  const options = review.options.filter((o) => !o.from_ai);
  const custom = review.custom ?? [];
  const [userPicked, setUserPicked] = useState<string | null>(null);
  // Keep live updates to review.suggested (CHOICE-MEMORY-5a, ARTIST-VARIANTS-12h) reflected
  // while the reviewer hasn't clicked an option yet, or if a clicked option was removed.
  const validUserPicked =
    userPicked !== null &&
    (userPicked === CUSTOM ||
      userPicked.startsWith(AI_PREFIX) ||
      options.some((o) => o.key === userPicked))
      ? userPicked
      : null;
  const picked =
    validUserPicked ??
    review.suggested ??
    (options.length === 0 && custom.length > 0 ? CUSTOM : "");
  const setPicked = (next: string) => {
    setUserPicked(next);
  };
  // Only edited fields are sent: an empty value deletes the tag (engine/choices.py).
  const [edited, setEdited] = useState<Record<string, FieldValue>>({});
  const values = { ...initialValues(review), ...edited };
  const [note, setNote] = useState("");
  const [unpicked, setUnpicked] = useState<Set<string>>(() => new Set());
  const toggle = (key: string) => {
    setUnpicked((s) => {
      const next = new Set(s);
      if (next.has(key)) next.delete(key);
      else next.add(key);
      return next;
    });
  };
  const pickedVariant = options.find((o) => o.key === picked)?.variant;
  const isRename = pickedVariant?.kind === "rename";
  const renameAlbums = isRename ? (pickedVariant.album_ids?.length ?? 0) : 0;
  const renameMoves = isRename ? (pickedVariant.moves?.length ?? 0) : 0;
  const renameStep = isRename ? (pickedVariant.move_step_id ?? null) : null;
  const differentPairs =
    pickedVariant?.kind === "different"
      ? (pickedVariant.pairs ?? []).filter((p) => !unpicked.has(pairKey(p)))
      : null;
  const decide = useMutation({
    mutationFn: async (body: Body) =>
      ok(
        await api.POST("/api/choices/{review_id}/decision", {
          params: { path: { review_id: review.id } },
          body: { known_name: false, ...body, note: note.trim() || null },
        }),
      ),
    onSuccess: (res) => {
      markDecided(jobOf(res));
      void queryClient.invalidateQueries({ queryKey: ["review"] });
    },
  });
  const choose = () => {
    if (picked.startsWith(AI_PREFIX)) {
      // An AI suggestion is an ordinary decision that says it was one (AI-SUGGEST-6).
      const rank = Number(picked.slice(AI_PREFIX.length));
      const s = (review.ai?.suggestions ?? []).find((x) => x.rank === rank);
      if (!s) return;
      if (s.option) decide.mutate({ decision: "choose", option: s.option, ai_suggestion: rank });
      else
        decide.mutate({
          decision: "choose",
          option: CUSTOM,
          values: fitted(s.values ?? {}, custom),
          ai_suggestion: rank,
        });
      return;
    }
    if (picked === CUSTOM) decide.mutate({ decision: "choose", option: CUSTOM, values: edited });
    else
      decide.mutate({
        decision: "choose",
        option: picked,
        ...(differentPairs && { different: differentPairs }),
      });
  };
  const shown = Object.entries(review.shown ?? {});

  return (
    <Stack gap="sm" data-testid="choice-review">
      <Text size="sm" data-testid="choice-album">
        {withYear(review.label, review)}
      </Text>
      {review.message && <Text size="sm">{review.message}</Text>}
      <SearchLinkGroups groups={review.search_link_groups} query={choiceLinkQuery(review)} />
      {shown.length > 0 && (
        <Table w="auto" withRowBorders verticalSpacing={2} data-testid="choice-shown">
          <Table.Tbody>
            {shown.map(([field, value]) => {
              const matched = review.matched_shown?.includes(field) === true; // REVIEW-POLISH-7
              return (
                <Table.Tr
                  key={field}
                  data-matched={matched || undefined}
                  bg={matched ? "var(--mantine-color-teal-light)" : undefined}
                >
                  <Table.Td>
                    <Text size="sm" c="dimmed" ff="monospace">
                      {field}
                    </Text>
                  </Table.Td>
                  <Table.Td>
                    <Group gap="xs" wrap="nowrap">
                      <Text size="sm">{display(value, review.shown_kinds?.[field])}</Text>
                      {matched && (
                        <Badge size="xs" color="teal" variant="light">
                          matched
                        </Badge>
                      )}
                    </Group>
                  </Table.Td>
                </Table.Tr>
              );
            })}
          </Table.Tbody>
        </Table>
      )}
      <MatchingTracks review={review} />
      <Radio.Group value={picked} onChange={setPicked} aria-label="Options">
        <Stack gap="xs">
          {options.map((o) => (
            <div key={o.key} data-testid="choice-option">
              <Radio
                value={o.key}
                disabled={
                  decide.isPending ||
                  decide.isSuccess ||
                  (o.variant?.move_problems ?? []).length > 0
                }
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
                    {o.key === review.suggested && (
                      <Badge size="xs" variant="light">
                        suggested
                      </Badge>
                    )}
                    {o.matched > 1 && (
                      <Text size="xs" c="dimmed">
                        matches {o.matched} values
                      </Text>
                    )}
                    <OptionMarks offer={o} total={review.remember?.total ?? 0} />
                  </Group>
                }
              />
              {o.description && (
                <Text size="xs" c="dimmed" pl={28} data-testid="choice-description">
                  {o.description}
                </Text>
              )}
              <Stack gap={0} pl={28} data-testid="choice-preview">
                {o.remembers != null && (
                  <Text size="xs" c="dimmed" data-testid="choice-remembers">
                    Remembers &ldquo;{o.remembers}&rdquo; as one artist name, so it isn&rsquo;t
                    asked again
                  </Text>
                )}
                {o.variant && (
                  <VariantDetails variant={o.variant} unpicked={unpicked} onToggle={toggle} />
                )}
                <OptionScope offer={o} tracks={review.tracks} />
                {(o.preview ?? []).map((p) => (
                  <Text key={`${p.target.id}:${p.field}`} size="xs" c="dimmed" ff="monospace">
                    {p.target.scope === "item" ? `${p.target.id} ` : ""}
                    {p.field}: {show(p.before ?? null) || "(empty)"} →{" "}
                    {p.deleted ? "(deleted)" : show(p.after ?? null) || "(empty)"}
                  </Text>
                ))}
              </Stack>
            </div>
          ))}
          {custom.length > 0 && (
            <div data-testid="choice-custom">
              <Radio
                value={CUSTOM}
                disabled={decide.isPending || decide.isSuccess}
                label={
                  <Text size="sm" fw={500}>
                    Custom
                  </Text>
                }
              />
              {picked === CUSTOM && (
                <Stack gap="xs" pl={28} pt={4}>
                  {custom.map((c) =>
                    c.kind === "list" ? (
                      <TagsInput
                        key={c.field}
                        size="xs"
                        label={c.field}
                        value={Array.isArray(values[c.field]) ? (values[c.field] as string[]) : []}
                        onChange={(next) => {
                          setEdited({ ...edited, [c.field]: next });
                        }}
                        data={c.suggestions ?? []}
                        limit={20}
                        splitChars={[]}
                        acceptValueOnBlur
                        clearable
                        description={hint(c.suggestions, review.learn != null)}
                      />
                    ) : (c.suggestions ?? []).length > 0 ? (
                      <Autocomplete
                        key={c.field}
                        size="xs"
                        label={c.field}
                        data={c.suggestions ?? []}
                        limit={20}
                        value={show(values[c.field] ?? null)}
                        onChange={(next) => {
                          setEdited({ ...edited, [c.field]: next });
                        }}
                        description={hint(c.suggestions, review.learn != null)}
                      />
                    ) : (
                      <TextInput
                        key={c.field}
                        size="xs"
                        label={c.field}
                        value={show(values[c.field] ?? null)}
                        onChange={(e) => {
                          setEdited({ ...edited, [c.field]: e.currentTarget.value });
                        }}
                      />
                    ),
                  )}
                </Stack>
              )}
            </div>
          )}
          {review.ai_input != null && (
            <AISuggestionsSection review={review} disabled={decide.isPending || decide.isSuccess} />
          )}
          <ReviewQuestion review={review} />
        </Stack>
      </Radio.Group>
      {decide.error && <Alert color="red">{decide.error.message}</Alert>}
      {decide.isSuccess ? (
        <Text size="sm" c="dimmed" data-testid="decision-sent">
          {decide.variables.decision === "choose"
            ? "Applying the choice."
            : decide.variables.decision === "skip"
              ? "Left unchanged."
              : "Rejected."}
        </Text>
      ) : (
        <>
          <NoteField value={note} onChange={setNote} disabled={decide.isPending} />
          {isRename && (pickedVariant.move_problems ?? []).length === 0 && (
            <Alert color="yellow" p="xs" data-testid="variant-rename-warning">
              <Text size="xs">
                Queues a rename of {renameAlbums} existing library album(s)
                {renameMoves > 0
                  ? ` and ${String(renameMoves)} folder move(s)`
                  : " (no folders move)"}
                {renameStep
                  ? ` — runs when accepted at ${renameStep}.`
                  : " — runs when the album's move is accepted."}
              </Text>
            </Alert>
          )}
          <Group gap="xs" justify="flex-end">
            <Button
              size="xs"
              color={isRename ? "yellow" : undefined}
              disabled={decide.isPending || picked === "" || differentPairs?.length === 0}
              loading={decide.isPending && decide.variables.decision === "choose"}
              onClick={choose}
            >
              {isRename
                ? renameStep
                  ? `Queue rename of ${String(renameAlbums)} library album(s) at ${renameStep}`
                  : `Queue rename of ${String(renameAlbums)} library album(s)`
                : "Apply"}
            </Button>
            <Button
              size="xs"
              variant="default"
              disabled={decide.isPending}
              onClick={() => {
                decide.mutate({ decision: "skip" });
              }}
            >
              Skip
            </Button>
            <Button
              size="xs"
              variant="light"
              color="red"
              disabled={decide.isPending}
              onClick={() => {
                decide.mutate({ decision: "reject" });
              }}
            >
              Reject
            </Button>
          </Group>
        </>
      )}
    </Stack>
  );
}

/** "current" when the option changes nothing, and how often it was chosen before for the
 * album's remembered value (F-CHOICE-MEMORY CHOICE-MEMORY-1, -5). */
export function OptionMarks({
  offer,
  total,
}: {
  offer: { current?: boolean; remembered?: number };
  total: number;
}) {
  return (
    <>
      {offer.current && (
        <Badge size="xs" variant="outline" color="gray" data-testid="choice-current">
          current
        </Badge>
      )}
      {(offer.remembered ?? 0) > 0 && (
        <Text size="xs" c="dimmed" data-testid="choice-remembered">
          remembered {offer.remembered} of {Math.max(total, offer.remembered ?? 0)}
        </Text>
      )}
    </>
  );
}

/** What an option covers (F-CHOICE-SCOPE): "Changes nothing" for a no-change option
 * (CHOICE-SCOPE-1), the whole album when it changes an album field (CHOICE-SCOPE-7). */
export function OptionScope({
  offer,
  tracks,
}: {
  offer: { no_change: boolean; album_scope: boolean };
  tracks?: number;
}) {
  if (offer.no_change) {
    return (
      <Text size="xs" c="dimmed" data-testid="choice-no-change">
        Changes nothing
      </Text>
    );
  }
  if (!offer.album_scope) return null;
  return (
    <Text size="xs" c="dimmed" data-testid="choice-album-scope">
      {tracks
        ? `Applies to the whole album (${String(tracks)} tracks)`
        : "Applies to the whole album"}
    </Text>
  );
}

/** The tracks the step's `show_tracks` matched, so the reviewer sees why the album is here
 * (F-CHOICE-GROUPS CHOICE-GROUPS-12). Titles render as text (REVIEW-QUEUE-17). */
export function MatchingTracks({ review }: { review: ChoiceReview }) {
  const tracks = review.matched_tracks ?? [];
  const facts = review.matched_facts ?? [];
  if (tracks.length === 0) return null;
  const named = (list: readonly string[]) => (list.length > 0 ? ` (${list.join(", ")})` : "");
  return (
    <Stack gap={2} data-testid="matching-tracks">
      <Text size="xs" c="dimmed" fw={500}>
        Matching tracks
        {!review.matched_all && review.tracks > 0 && (
          <Text span size="xs" c="dimmed" data-testid="matching-count">
            : {String(tracks.length + review.matched_more)} of {String(review.tracks)} tracks match
          </Text>
        )}
      </Text>
      {review.matched_all ? (
        <Text size="sm" data-testid="matching-all">
          all {String(tracks.length + review.matched_more)} tracks{named(facts)}
        </Text>
      ) : (
        <>
          {tracks.map((t) => (
            <Text key={t.item_id} size="sm" data-testid="matching-track">
              {marked(t.label, t.title, t.spans ?? [])}
              <Text span size="xs" c="dimmed">
                {named(t.facts ?? [])}
              </Text>
            </Text>
          ))}
          {review.matched_more > 0 && (
            <Text size="xs" c="dimmed" data-testid="matching-more">
              and {String(review.matched_more)} more
            </Text>
          )}
        </>
      )}
    </Stack>
  );
}

/** `label` with the `spans` of its `title` suffix in `<mark>` (CHOICE-SCOPE-6). Built from
 * offsets as text nodes, never as HTML (REVIEW-QUEUE-17). */
export function marked(label: string, title: string, spans: readonly (readonly number[])[]) {
  if (spans.length === 0 || !title || !label.endsWith(title)) return label;
  const base = label.length - title.length;
  const out: ReactNode[] = [label.slice(0, base)];
  let at = 0;
  for (const [start = 0, end = 0] of spans) {
    if (start < at || end <= start || end > title.length) continue;
    out.push(title.slice(at, start), <mark key={start}>{title.slice(start, end)}</mark>);
    at = end;
  }
  out.push(title.slice(at));
  return out;
}

/** The custom input's help (TAGS-CHOOSE-4, -10): known values drop down while typing. */
export function hint(suggestions: string[] | undefined, learns: boolean): string {
  if ((suggestions ?? []).length === 0) return "One value per entry; press Enter to add one";
  return learns
    ? "Type to pick a known value, or a new one (remembered); press Enter to add"
    : "Type to pick a known value, or a new one; press Enter to add";
}

/** A new AI value comes as a list; a text custom field takes it as one string. */
function fitted(
  values: Record<string, string[]>,
  custom: ChoiceReview["custom"],
): Record<string, FieldValue> {
  const out: Record<string, FieldValue> = {};
  for (const [field, v] of Object.entries(values)) {
    const kind = (custom ?? []).find((c) => c.field === field)?.kind;
    out[field] = kind === "list" ? v : v.join("; ");
  }
  return out;
}
