import { Anchor, Badge, Button, Group, Stack, Text, UnstyledButton } from "@mantine/core";
import { useMemo, useState } from "react";
import {
  buildDestinationTree,
  cycleStops,
  expandedForLevel,
  type TreeEntry,
  type TreeFile,
  type TreeFolder,
} from "../lib/fileTree";

const KIND_LABEL: Record<TreeFile["kind"], string> = {
  item: "track",
  art: "cover",
  artifact: "artifact",
};

/** Browsable destination file tree built from planned `dst` paths (S-LIBRARY-MOVE
 * LIBRARY-MOVE-16a, -16b). Every folder level is individually collapsible and starts
 * collapsed by default; with `cycleLevels`, a button cycles expansion depth. */
export function DestinationTree({
  entries,
  cycleLevels = false,
  onJump,
}: {
  entries: readonly TreeEntry[];
  cycleLevels?: boolean;
  onJump?: (itemId: string) => void;
}) {
  const tree = useMemo(() => buildDestinationTree(entries), [entries]);
  const stops = useMemo(() => cycleStops(tree.maxDepth), [tree.maxDepth]);
  const [stopIndex, setStopIndex] = useState(0);
  const [expanded, setExpanded] = useState<Set<string>>(() => new Set());

  if (tree.fileCount === 0) return null;

  const currentIndex = stopIndex < stops.length ? stopIndex : 0;
  const nextIndex = (currentIndex + 1) % stops.length;
  const currentStop = stops[currentIndex] ?? { openBelow: 0, label: "Collapsed" };
  const nextStop = stops[nextIndex] ?? { openBelow: 0, label: "Collapsed" };

  const cycle = () => {
    setStopIndex(nextIndex);
    setExpanded(expandedForLevel(tree.folders, nextStop.openBelow));
  };

  const toggleFolder = (path: string) => {
    setExpanded((old) => {
      const next = new Set(old);
      if (next.has(path)) next.delete(path);
      else next.add(path);
      return next;
    });
  };

  const cycleLabel = nextStop.openBelow === 0 ? "Collapse all" : `Expand: ${nextStop.label}`;

  return (
    <Stack gap={4} data-testid="destination-tree">
      <Group justify="space-between" gap="xs">
        <Text size="xs" c="dimmed" ff="monospace" data-testid="tree-root">
          {tree.root}/
        </Text>
        {cycleLevels && stops.length > 1 && (
          <Group gap="xs">
            <Text size="xs" c="dimmed" data-testid="tree-level">
              {currentStop.label}
            </Text>
            <Button size="compact-xs" variant="light" data-testid="tree-cycle" onClick={cycle}>
              {cycleLabel}
            </Button>
          </Group>
        )}
      </Group>
      <Stack gap={2}>
        {tree.folders.map((folder) => (
          <FolderBranch
            key={folder.path}
            folder={folder}
            expanded={expanded}
            onToggle={toggleFolder}
            onJump={onJump}
          />
        ))}
        {tree.files.map((file) => (
          <FileLeaf key={file.path} file={file} indent={0} />
        ))}
      </Stack>
    </Stack>
  );
}

function FolderBranch({
  folder,
  expanded,
  onToggle,
  onJump,
}: {
  folder: TreeFolder;
  expanded: ReadonlySet<string>;
  onToggle: (path: string) => void;
  onJump?: (itemId: string) => void;
}) {
  const open = expanded.has(folder.path);
  const meta =
    folder.albumCount > 1
      ? `${String(folder.albumCount)} albums · ${String(folder.fileCount)} files`
      : `${String(folder.fileCount)} file${folder.fileCount === 1 ? "" : "s"}`;
  return (
    <Stack gap={2} data-testid="tree-folder" data-depth={folder.depth}>
      <Group gap="xs" wrap="nowrap" pl={folder.depth * 16}>
        <UnstyledButton
          type="button"
          aria-expanded={open}
          data-testid="tree-folder-toggle"
          onClick={() => {
            onToggle(folder.path);
          }}
        >
          <Group gap={6} wrap="nowrap">
            <Text size="xs" c="dimmed" ff="monospace" w={10}>
              {open ? "▾" : "▸"}
            </Text>
            <Text size="xs" ff="monospace" fw={folder.depth === 0 ? 600 : 500}>
              {folder.name}/
            </Text>
            <Text size="xs" c="dimmed">
              ({meta})
            </Text>
          </Group>
        </UnstyledButton>
        {onJump !== undefined && folder.itemId !== null && (
          <Anchor
            component="button"
            type="button"
            size="xs"
            data-testid="tree-jump"
            onClick={() => {
              if (folder.itemId !== null) onJump(folder.itemId);
            }}
          >
            Jump
          </Anchor>
        )}
      </Group>
      {open && (
        <>
          {folder.folders.map((child) => (
            <FolderBranch
              key={child.path}
              folder={child}
              expanded={expanded}
              onToggle={onToggle}
              onJump={onJump}
            />
          ))}
          {folder.files.map((file) => (
            <FileLeaf key={file.path} file={file} indent={(folder.depth + 1) * 16} />
          ))}
        </>
      )}
    </Stack>
  );
}

function FileLeaf({ file, indent }: { file: TreeFile; indent: number }) {
  return (
    <Group gap="xs" wrap="nowrap" pl={indent + 16} data-testid="tree-file" data-kind={file.kind}>
      <Text size="xs" ff="monospace">
        {file.name}
      </Text>
      <Badge size="xs" variant="light" color={file.kind === "item" ? "gray" : "blue"}>
        {KIND_LABEL[file.kind]}
      </Badge>
    </Group>
  );
}
