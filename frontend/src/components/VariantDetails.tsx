import { Alert, Anchor, Checkbox, List, Stack, Text } from "@mantine/core";
import { useState } from "react";
import type { VariantCarry, VariantChoice, VariantMove } from "../api/types";

const SHOWN_MOVES = 5;

const CARRY = {
  remember: "remembered decisions",
  known_name: "known artist name",
  different: "“different artists” pairs",
} as const;

export function formatCarry(carry: readonly VariantCarry[]): string {
  return carry
    .map((c) =>
      c.kind === "remember"
        ? `${c.file ?? ""}: ${String(c.count)} ${CARRY.remember}`
        : c.kind === "different"
          ? `${String(c.count)} ${CARRY.different}`
          : CARRY.known_name,
    )
    .join("; ");
}

/** Collapsible list of library folder moves: shows the first 5, collapses the rest
 * behind a toggle (ARTIST-VARIANTS-12g, LIBRARY-MOVE-20). */
export function VariantMovesList({ moves }: { moves: readonly VariantMove[] }) {
  const [showAllMoves, setShowAllMoves] = useState(false);
  if (moves.length === 0) return null;
  const visibleMoves = showAllMoves ? moves : moves.slice(0, SHOWN_MOVES);
  return (
    <>
      <List size="xs" c="dimmed" data-testid="variant-moves">
        {visibleMoves.map((m) => (
          <List.Item key={m.album_id}>
            <Text size="xs" c="dimmed" ff="monospace">
              {m.src_dir} → {m.dst_dir} ({m.files} files)
            </Text>
          </List.Item>
        ))}
      </List>
      {moves.length > SHOWN_MOVES && (
        <Anchor
          component="button"
          type="button"
          size="xs"
          w="fit-content"
          data-testid="variant-moves-toggle"
          onClick={() => {
            setShowAllMoves((v) => !v);
          }}
        >
          {showAllMoves
            ? "Show fewer folder moves"
            : `Show all ${String(moves.length)} folder moves`}
        </Anchor>
      )}
    </>
  );
}

/** F-ARTIST-VARIANTS ARTIST-VARIANTS-10 .. -12e: what a variant option does beyond this
 * album: the library albums it renames, the folders that move, what it can't move, and the
 * memories that follow the new spelling. */
export const pairKey = (p: readonly string[]) => p.join("\u0000");

export function VariantDetails({
  variant,
  unpicked,
  onToggle,
}: {
  variant: VariantChoice;
  /** "Different artists": pairs ticked off, so not remembered (ARTIST-VARIANTS-13). */
  unpicked?: ReadonlySet<string>;
  onToggle?: (key: string) => void;
}) {
  const how =
    variant.matched_by === "fuzzy" && variant.ratio != null
      ? `similar spelling (${variant.ratio.toFixed(2)})`
      : ({
          key: "same spelling rules",
          mbid: "same MusicBrainz artist",
          sort: "same sort name",
        }[variant.matched_by] ?? variant.matched_by);
  const moves = variant.moves ?? [];
  const problems = variant.move_problems ?? [];
  const carry = variant.carry ?? [];
  const albums = variant.albums ?? [];
  const more = (variant.album_ids ?? []).length - albums.length;
  return (
    <Stack gap={2} data-testid="variant-details">
      {variant.kind !== "different" && (
        <Text size="xs" c="dimmed">
          Matched by {how}
        </Text>
      )}
      {variant.kind === "rename" && albums.length > 0 && (
        <Text size="xs" c="dimmed" data-testid="variant-albums">
          Renames: {albums.join("; ")}
          {more > 0 ? ` and ${String(more)} more` : ""}
        </Text>
      )}
      <VariantMovesList moves={moves} />
      {problems.length > 0 && (
        <Alert color="red" p={6} data-testid="variant-problems">
          <Text size="xs">Can&rsquo;t rename: {problems.join("; ")}</Text>
        </Alert>
      )}
      {carry.length > 0 && (
        <Text size="xs" c="dimmed" data-testid="variant-carry">
          Also moves to the new spelling: {formatCarry(carry)}
        </Text>
      )}
      {variant.kind === "different" && (variant.pairs ?? []).length > 0 && (
        <Stack gap={2} data-testid="variant-pairs">
          <Text size="xs" c="dimmed">
            Not asked again for the ticked pairs. Untick a real spelling difference so it is still
            caught:
          </Text>
          {(variant.pairs ?? []).map((p) => (
            <Checkbox
              key={pairKey(p)}
              size="xs"
              label={p.join(" / ")}
              checked={!unpicked?.has(pairKey(p))}
              disabled={onToggle === undefined}
              onChange={() => onToggle?.(pairKey(p))}
            />
          ))}
        </Stack>
      )}
    </Stack>
  );
}
