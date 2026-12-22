import { Alert, Badge, Button, Group, Stack, Table, Text, Tooltip } from "@mantine/core";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useMemo, useState } from "react";
import { api, ok } from "../api/client";
import type { ChangeSet, PendingVariantRename, PlannedEditionRename } from "../api/types";
import { AlbumCheck } from "./AlbumCheck";
import { DestinationTree } from "./DestinationTree";
import { Diff } from "./Diff";
import { useFold } from "./Fold";
import { HeaderActions } from "./HeaderActions";
import { TokenBadge } from "./MatchBadge";
import { commonDir, relative } from "../lib/paths";
import { NoteField } from "./NoteField";
import { jobOf, useMarkDecided } from "./Decided";
import { VariantMovesList, formatCarry } from "./VariantDetails";

type FileEffect = NonNullable<ChangeSet["files"]>[number];

/** True when every planned file effect is a copy (a move carrying subfolder cover copies is still a move). */
export function isCopyMove(files: readonly FileEffect[] | null | undefined): boolean {
  return !!files && files.length > 0 && files.every((f) => f.mode === "copy");
}

/** Old and new album folder: those of the tracked files (items and art), so artifacts
 * in sub-folders don't shift them. */
export function folders(files: FileEffect[]): { from: string; to: string } {
  const tracked = files.filter((f) => f.kind !== "artifact");
  const use = tracked.length > 0 ? tracked : files;
  return { from: commonDir(use.map((f) => f.src)), to: commonDir(use.map((f) => f.dst)) };
}

const KIND_SAYS: Record<FileEffect["kind"], string> = {
  item: "track",
  art: "cover",
  artifact: "artifact",
};

/** A FileChangeSet in the review queue (S-LIBRARY-MOVE LIBRARY-MOVE-16): the album's old
 * and new folder and each file's old and new name. It is accepted or rejected as a whole,
 * so an album never ends up split across folders. */
/** Where the album can be sent back to instead (REVIEW-QUEUE-22). */
export interface SendBack {
  runId: string;
  album: string;
  to: string;
}

export function FileChangeSetView({
  id,
  changeset,
  back,
}: {
  id: string;
  changeset: ChangeSet;
  back?: SendBack | null;
}) {
  const queryClient = useQueryClient();
  const markDecided = useMarkDecided();
  const [note, setNote] = useState("");
  const decide = useMutation({
    mutationFn: async (decision: "accept" | "reject") =>
      ok(
        await api.POST("/api/changesets/{changeset_id}/decision", {
          params: { path: { changeset_id: id } },
          body: { decision, note: note.trim() === "" ? null : note.trim() },
        }),
      ),
    onSuccess: (res) => {
      markDecided(jobOf(res));
      void queryClient.invalidateQueries({ queryKey: ["review"] });
    },
  });
  const sendBack = useMutation({
    mutationFn: async (b: SendBack) =>
      ok(
        await api.POST("/api/runs/{run_id}/lanes/{album_id}/back", {
          params: { path: { run_id: b.runId, album_id: b.album } },
          body: { to_step: b.to },
        }),
      ),
    onSuccess: () => {
      markDecided();
      void queryClient.invalidateQueries({ queryKey: ["review"] });
    },
  });
  const reopenVariant = useMutation({
    mutationFn: async (toStep: string) => {
      const runId = changeset.run_id ?? back?.runId;
      const albumId = changeset.album?.id ?? back?.album;
      if (!runId || !albumId) throw new Error("missing run or album id");
      return ok(
        await api.POST("/api/runs/{run_id}/lanes/{album_id}/reopen", {
          params: { path: { run_id: runId, album_id: albumId } },
          body: { to_step: toStep, workflow: "stored" },
        }),
      );
    },
    onSuccess: (res) => {
      markDecided(jobOf(res));
      void queryClient.invalidateQueries({ queryKey: ["review"] });
    },
  });
  const busy = decide.isPending || sendBack.isPending || reopenVariant.isPending;
  const entries = useMemo(
    () => [{ itemId: id, files: changeset.files ?? [] }] as const,
    [id, changeset.files],
  );
  const files = entries[0].files;
  const renames: readonly PendingVariantRename[] = changeset.variant_renames ?? [];
  const editions: readonly PlannedEditionRename[] = changeset.edition_renames ?? [];
  const hasRenames = renames.length > 0 || editions.length > 0;
  const totalRenameAlbums =
    renames.reduce((sum, r) => sum + (r.album_ids?.length ?? 0), 0) + editions.length;
  const totalRenameMoves =
    renames.reduce((sum, r) => sum + (r.moves?.length ?? 0), 0) +
    editions.filter((r) => r.dst_dir && r.dst_dir !== r.src_dir).length;
  const hasRenameProblems =
    renames.some((r) => (r.move_problems?.length ?? 0) > 0) ||
    editions.some((r) => (r.problems?.length ?? 0) > 0);
  const canReopen =
    (changeset.run_id ?? back?.runId) != null && (changeset.album?.id ?? back?.album) != null;
  const { from, to } = folders(files);
  const copy = isCopyMove(files);
  const stamp = changeset.stamp;
  const fold = useFold(files);
  const [open, setOpen] = useState(false);

  const n = `${String(files.length)} file${files.length === 1 ? "" : "s"}`;
  const renameOnly = files.length === 0; // album already in place (LIBRARY-MOVE-20a)

  // One line per album; the files behind "Show the N files" (UI-REFRESH-21).
  return (
    <Stack gap={6} data-testid="file-changeset">
      <AlbumCheck changeset={changeset} />
      <Group gap="xs" wrap="wrap" data-testid="file-folders">
        {!renameOnly && <TokenBadge token="changed">{copy ? "copy" : "move"}</TokenBadge>}
        {hasRenames && (
          <Badge size="xs" color="yellow" variant="light" data-testid="move-rename-badge">
            {totalRenameMoves > 0
              ? `renames library · ${String(totalRenameMoves)} folder(s)`
              : "renames library"}
          </Badge>
        )}
        {renameOnly ? (
          <Text size="sm" c="dimmed" data-testid="already-in-place">
            {editions.length > 0
              ? "Already in place for now; it may still move once the library albums are renamed."
              : "Already in place; nothing moves."}
          </Text>
        ) : (
          <>
            <Text size="sm" ff="monospace" data-testid="old-folder">
              <Diff old={from} new={to} side="old" />
            </Text>
            <Text size="sm" c="dimmed" aria-label="to">
              →
            </Text>
            <Text size="sm" ff="monospace" data-testid="new-folder">
              <Diff old={from} new={to} side="new" />
            </Text>
            <Button
              variant="subtle"
              size="compact-xs"
              aria-expanded={open}
              onClick={() => {
                setOpen((o) => !o);
              }}
            >
              {open ? "Hide the files" : `Show the ${n}`}
            </Button>
          </>
        )}
      </Group>
      {!renameOnly && <DestinationTree entries={entries} />}
      <EditionRenamesWarning renames={editions} />
      {renames.length > 0 && (
        <Alert color="yellow" p="xs" data-testid="move-rename-warning">
          <Stack gap={6}>
            {renames.map((r) => {
              const affectedCount = r.album_ids?.length ?? 0;
              const albums = r.albums ?? [];
              const more = affectedCount - albums.length;
              const moves = r.moves ?? [];
              const problems = r.move_problems ?? [];
              const carry = r.carry ?? [];
              return (
                <Stack key={r.review_id} gap={4}>
                  <Text size="xs" fw={500}>
                    {affectedCount > 0
                      ? `Accepting will rename ${String(affectedCount)} existing library album(s): “${r.old}” → “${r.new}”`
                      : `Queued rename “${r.old}” → “${r.new}” (already renamed in the library).`}
                  </Text>
                  {albums.length > 0 && (
                    <Text size="xs" c="dimmed" data-testid="move-rename-albums">
                      Renames: {albums.join("; ")}
                      {more > 0 ? ` and ${String(more)} more` : ""}
                    </Text>
                  )}
                  <VariantMovesList moves={moves} />
                  {carry.length > 0 && (
                    <Text size="xs" c="dimmed" data-testid="move-rename-carry">
                      Also moves to the new spelling: {formatCarry(carry)}
                    </Text>
                  )}
                  {r.spelling_changed && (
                    <Group gap="xs" wrap="wrap" data-testid="move-rename-spelling-changed">
                      <Text size="xs" fw={500}>
                        This album&rsquo;s {r.field} changed since {r.variant_step_id} (now &ldquo;
                        {r.current_value ?? "(empty)"}&rdquo;, queued rename keeps &ldquo;{r.new}
                        &rdquo;).
                      </Text>
                      {canReopen && (
                        <Button
                          size="compact-xs"
                          variant="default"
                          disabled={busy}
                          loading={
                            reopenVariant.isPending && reopenVariant.variables === r.variant_step_id
                          }
                          data-testid="move-rename-back"
                          onClick={() => {
                            reopenVariant.mutate(r.variant_step_id);
                          }}
                        >
                          Back to {r.variant_step_id}
                        </Button>
                      )}
                    </Group>
                  )}
                  {problems.length > 0 && (
                    <Alert color="red" p={6} data-testid="move-rename-problems">
                      <Text size="xs">
                        Can&rsquo;t rename library albums: {problems.join("; ")}
                      </Text>
                    </Alert>
                  )}
                </Stack>
              );
            })}
          </Stack>
        </Alert>
      )}
      {open && (
        <>
          {stamp && (
            <Text size="sm" data-testid="file-stamp">
              Sets{" "}
              <Text span ff="monospace">
                {stamp.field}
              </Text>{" "}
              to the day it {copy ? "is copied" : "moves"}.
            </Text>
          )}
          <Table data-testid="file-effects" fz="sm" verticalSpacing={2}>
            <Table.Thead>
              <Table.Tr>
                <Table.Th>Kind</Table.Th>
                <Table.Th>Old name</Table.Th>
                <Table.Th>New name</Table.Th>
              </Table.Tr>
            </Table.Thead>
            <Table.Tbody>
              {fold.shown.map((f) => (
                <Table.Tr
                  key={`${f.src}\u0000${f.dst}`}
                  data-testid="file-effect"
                  data-kind={f.kind}
                >
                  <Table.Td c="dimmed">{KIND_SAYS[f.kind]}</Table.Td>
                  <Table.Td ff="monospace" data-testid="old-name">
                    <Diff old={relative(f.src, from)} new={relative(f.dst, to)} side="old" />
                  </Table.Td>
                  <Table.Td ff="monospace" data-testid="new-name">
                    <Diff old={relative(f.src, from)} new={relative(f.dst, to)} side="new" />
                  </Table.Td>
                </Table.Tr>
              ))}
            </Table.Tbody>
          </Table>
          {fold.control}
          <Text size="xs" c="dimmed">
            Accepted or rejected as a whole album, never file by file.
          </Text>
          {!decide.isSuccess && !sendBack.isSuccess && !reopenVariant.isSuccess && (
            <NoteField value={note} onChange={setNote} />
          )}
        </>
      )}
      {decide.error && <Alert color="red">{decide.error.message}</Alert>}
      {sendBack.error && <Alert color="red">{sendBack.error.message}</Alert>}
      {reopenVariant.error && <Alert color="red">{reopenVariant.error.message}</Alert>}
      {decide.isSuccess || sendBack.isSuccess || reopenVariant.isSuccess ? (
        <HeaderActions>
          <Text size="sm" c="dimmed" data-testid="decision-sent">
            {reopenVariant.isSuccess
              ? `Sent back to ${reopenVariant.variables}…`
              : sendBack.isSuccess
                ? `Sent back to ${sendBack.variables.to}…`
                : decide.variables === "accept"
                  ? renameOnly
                    ? "Renaming…"
                    : copy
                      ? "Copying…"
                      : "Moving…"
                  : "Rejecting…"}
          </Text>
        </HeaderActions>
      ) : (
        <>
          <HeaderActions>
            <Button
              size="xs"
              color={hasRenames ? "yellow" : undefined}
              disabled={busy || hasRenameProblems}
              loading={decide.isPending && decide.variables === "accept"}
              onClick={() => {
                decide.mutate("accept");
              }}
            >
              {renameOnly
                ? `Rename ${String(totalRenameAlbums)} library album(s)`
                : hasRenames
                  ? `${copy ? "Copy" : "Move"} album & rename ${String(totalRenameAlbums)} library album(s)`
                  : copy
                    ? "Copy album"
                    : "Move album"}
            </Button>
            {back && (
              <Tooltip
                multiline
                w={300}
                label={`Discard this move and reopen ${back.to} for this album. Tags already written stay.`}
              >
                <Button
                  size="xs"
                  variant="default"
                  disabled={busy}
                  loading={sendBack.isPending}
                  onClick={() => {
                    sendBack.mutate(back);
                  }}
                >
                  Back to {back.to}
                </Button>
              </Tooltip>
            )}
            <Tooltip
              multiline
              w={300}
              label="Leaves the album in staging with its tags as they are now, and ends its part of the run."
            >
              <Button
                size="xs"
                color="red"
                variant="light"
                disabled={busy}
                loading={decide.isPending && decide.variables === "reject"}
                onClick={() => {
                  decide.mutate("reject");
                }}
              >
                Reject
              </Button>
            </Tooltip>
          </HeaderActions>
        </>
      )}
    </Stack>
  );
}

/** Library copies an Edition review renamed, retitled and moved before this album when
 * the move is accepted (F-EDITION-RENAMES EDITION-RENAMES-7). A problem names the copy
 * and blocks Accept until it is fixed. */
function EditionRenamesWarning({ renames }: { renames: readonly PlannedEditionRename[] }) {
  if (renames.length === 0) return null;
  return (
    <Alert color="yellow" p="xs" data-testid="edition-rename-warning">
      <Stack gap={4}>
        <Text size="xs" fw={500}>
          Accepting first renames{" "}
          {renames.length === 1
            ? "this library album"
            : `these ${String(renames.length)} library albums`}{" "}
          (Edition review):
        </Text>
        <Text size="xs" c="dimmed" data-testid="edition-rename-replan">
          Then this album&rsquo;s move is planned again, so its folder can still change: for
          example, beets&rsquo; <code>%aunique{"{}"}</code> stops adding a number once the titles
          differ.
        </Text>
        {renames.map((r) => (
          <Stack key={r.album_id} gap={2} data-testid={`edition-rename-${r.album_id}`}>
            <Text size="xs">
              {r.label}: “{r.old}” → “{r.new}”{r.ai ? " (AI suggestion)" : ""}
            </Text>
            {r.dst_dir && r.dst_dir !== r.src_dir && (
              <Text size="xs" ff="monospace" c="dimmed">
                {r.src_dir} → {r.dst_dir}
              </Text>
            )}
            {(r.problems?.length ?? 0) > 0 && (
              <Alert color="red" p={6} data-testid="edition-rename-problems">
                <Text size="xs">Can&rsquo;t rename: {(r.problems ?? []).join("; ")}</Text>
              </Alert>
            )}
          </Stack>
        ))}
      </Stack>
    </Alert>
  );
}
