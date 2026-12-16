import { Anchor, Group, Stack, Table, Text } from "@mantine/core";
import { Link } from "react-router";
import type { GateAlbum } from "../api/types";
import { useProfile } from "../hooks/useProfile";
import { formatValue, reviewLink } from "../lib/review";
import { tc } from "../theme";
import { useFold } from "./Fold";
import { GATE_TABLE, GateChanges } from "./GateChanges";
import { TokenBadge } from "./MatchBadge";
import { ReviewPlayer } from "./ReviewPlayer";

/** One album of a review gate (REVIEW-3, -4), with its player (REVIEW-AUDIO-1). */
export function GateAlbumView({ album }: { album: GateAlbum }) {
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
      {profile !== null && album.target.scope === "album" && (
        <ReviewPlayer profile={profile} albumId={album.target.id} />
      )}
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
