import { Alert, List, Stack, Text } from "@mantine/core";
import type { VariantChoice } from "../api/types";

const CARRY = {
  remember: "remembered decisions",
  known_name: "known artist name",
  different: "“different artists” pairs",
} as const;

/** F-ARTIST-VARIANTS ARTIST-VARIANTS-10 .. -12e: what a variant option does beyond this
 * album: the library albums it renames, the folders that move, what it can't move, and the
 * memories that follow the new spelling. */
export function VariantDetails({ variant }: { variant: VariantChoice }) {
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
      {moves.length > 0 && (
        <List size="xs" c="dimmed" data-testid="variant-moves">
          {moves.map((m) => (
            <List.Item key={m.album_id}>
              <Text size="xs" c="dimmed" ff="monospace">
                {m.src_dir} → {m.dst_dir} ({m.files} files)
              </Text>
            </List.Item>
          ))}
        </List>
      )}
      {problems.length > 0 && (
        <Alert color="red" p={6} data-testid="variant-problems">
          <Text size="xs">Can&rsquo;t rename: {problems.join("; ")}</Text>
        </Alert>
      )}
      {carry.length > 0 && (
        <Text size="xs" c="dimmed" data-testid="variant-carry">
          Also moves to the new spelling:{" "}
          {carry
            .map((c) =>
              c.kind === "remember"
                ? `${c.file ?? ""}: ${String(c.count)} ${CARRY.remember}`
                : c.kind === "different"
                  ? `${String(c.count)} ${CARRY.different}`
                  : CARRY.known_name,
            )
            .join("; ")}
        </Text>
      )}
      {variant.kind === "different" && (variant.pairs ?? []).length > 0 && (
        <Text size="xs" c="dimmed">
          Not asked again for: {(variant.pairs ?? []).map((p) => p.join(" / ")).join("; ")}
        </Text>
      )}
    </Stack>
  );
}
