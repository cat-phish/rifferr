import type { ChangeSet } from "../api/types";

export type FileEffect = NonNullable<ChangeSet["files"]>[number];

export interface TreeEntry {
  itemId: string;
  files: readonly FileEffect[];
}

export interface TreeFile {
  name: string;
  path: string;
  kind: FileEffect["kind"];
}

export interface TreeFolder {
  name: string;
  path: string;
  depth: number;
  folders: TreeFolder[];
  files: TreeFile[];
  fileCount: number;
  albumCount: number;
  /** Review queue item id when this folder is an album's destination folder (for Jump). */
  itemId: string | null;
}

export interface DestinationTreeData {
  root: string;
  folders: TreeFolder[];
  files: TreeFile[];
  fileCount: number;
  albumCount: number;
  maxDepth: number;
}

export interface CycleStop {
  /** Folders with `depth < openBelow` are expanded. */
  openBelow: number;
  label: string;
}

const NATURAL = new Intl.Collator(undefined, { numeric: true, sensitivity: "base" });

function dirname(path: string): string {
  const cut = path.lastIndexOf("/");
  return cut <= 0 ? "/" : path.slice(0, cut);
}

function commonPathDir(dirs: readonly string[]): string {
  if (dirs.length === 0) return "";
  let parts = (dirs[0] ?? "").split("/");
  for (const d of dirs.slice(1)) {
    const other = d.split("/");
    let n = 0;
    while (n < parts.length && n < other.length && parts[n] === other[n]) n += 1;
    parts = parts.slice(0, n);
  }
  return parts.join("/") || "/";
}

function albumDstDir(files: readonly FileEffect[]): string {
  const tracked = files.filter((f) => f.kind !== "artifact");
  const use = tracked.length > 0 ? tracked : files;
  return commonPathDir(use.map((f) => dirname(f.dst)));
}

/** Root to display above an album folder so artist and album levels stay visible. */
function candidateRoot(albumDir: string): string {
  const segments = albumDir.split("/").filter(Boolean);
  if (segments.length >= 3) return dirname(dirname(albumDir));
  if (segments.length >= 2) return dirname(albumDir);
  return "/";
}

function relativeSegments(path: string, root: string): string[] {
  const prefix = root === "/" ? "/" : `${root}/`;
  const rel = path.startsWith(prefix) ? path.slice(prefix.length) : path.replace(/^\/+/, "");
  return rel.split("/").filter(Boolean);
}

interface MutableFolder {
  name: string;
  path: string;
  depth: number;
  folders: Map<string, MutableFolder>;
  files: Map<string, TreeFile>;
  items: Set<string>;
  itemId: string | null;
}

/** Merge one or more proposed FileChangeSets' planned `dst` paths into a sorted folder tree
 * (S-LIBRARY-MOVE LIBRARY-MOVE-16a, -16b). */
export function buildDestinationTree(entries: readonly TreeEntry[]): DestinationTreeData {
  const nonEmpty = entries.filter((e) => e.files.length > 0);
  if (nonEmpty.length === 0) {
    return { root: "", folders: [], files: [], fileCount: 0, albumCount: 0, maxDepth: -1 };
  }
  const albumDirs = nonEmpty.map((e) => albumDstDir(e.files));
  const root = commonPathDir(albumDirs.map(candidateRoot));
  const rootNode: MutableFolder = {
    name: root,
    path: root,
    depth: -1,
    folders: new Map(),
    files: new Map(),
    items: new Set(),
    itemId: null,
  };

  const ensureFolder = (parent: MutableFolder, name: string, itemId: string): MutableFolder => {
    let child = parent.folders.get(name);
    if (child === undefined) {
      const path = parent.path === "/" ? `/${name}` : `${parent.path}/${name}`;
      child = {
        name,
        path,
        depth: parent.depth + 1,
        folders: new Map(),
        files: new Map(),
        items: new Set(),
        itemId: null,
      };
      parent.folders.set(name, child);
    }
    child.items.add(itemId);
    return child;
  };

  nonEmpty.forEach((entry, idx) => {
    const albumDir = albumDirs[idx] ?? "";
    rootNode.items.add(entry.itemId);
    // Walk and tag the album's own destination folder so the combined tree can jump to it.
    let albumNode: MutableFolder = rootNode;
    for (const seg of relativeSegments(albumDir, root)) {
      albumNode = ensureFolder(albumNode, seg, entry.itemId);
    }
    if (albumNode !== rootNode && albumNode.itemId === null) {
      albumNode.itemId = entry.itemId;
    }

    for (const f of entry.files) {
      const parts = relativeSegments(f.dst, root);
      if (parts.length === 0) continue;
      let cur = rootNode;
      for (const seg of parts.slice(0, -1)) {
        cur = ensureFolder(cur, seg, entry.itemId);
      }
      const name = parts[parts.length - 1] ?? f.dst;
      cur.files.set(f.dst, { name, path: f.dst, kind: f.kind });
    }
  });

  let maxDepth = -1;
  const finalize = (node: MutableFolder): TreeFolder => {
    if (node.depth > maxDepth) maxDepth = node.depth;
    const folders = [...node.folders.values()]
      .sort((a, b) => NATURAL.compare(a.name, b.name))
      .map(finalize);
    const files = [...node.files.values()].sort((a, b) => NATURAL.compare(a.name, b.name));
    const fileCount = files.length + folders.reduce((sum, f) => sum + f.fileCount, 0);
    return {
      name: node.name,
      path: node.path,
      depth: node.depth,
      folders,
      files,
      fileCount,
      albumCount: node.items.size,
      itemId: node.itemId,
    };
  };

  const folders = [...rootNode.folders.values()]
    .sort((a, b) => NATURAL.compare(a.name, b.name))
    .map(finalize);
  const files = [...rootNode.files.values()].sort((a, b) => NATURAL.compare(a.name, b.name));
  const fileCount = files.length + folders.reduce((sum, f) => sum + f.fileCount, 0);
  return { root, folders, files, fileCount, albumCount: rootNode.items.size, maxDepth };
}

/** Expansion depth stops for the combined tree's cycle button (LIBRARY-MOVE-16b):
 * Collapsed -> Artists -> Albums -> All files, skipping levels absent from this tree. */
export function cycleStops(maxDepth: number): CycleStop[] {
  const stops: CycleStop[] = [{ openBelow: 0, label: "Collapsed" }];
  if (maxDepth < 0) return stops;
  if (maxDepth === 0) {
    stops.push({ openBelow: 1, label: "All files" });
    return stops;
  }
  stops.push({ openBelow: 1, label: "Artists" });
  if (maxDepth === 1) {
    stops.push({ openBelow: 2, label: "All files" });
    return stops;
  }
  stops.push({ openBelow: 2, label: "Albums" });
  stops.push({ openBelow: maxDepth + 1, label: "All files" });
  return stops;
}

/** Folder paths expanded when every folder with `depth < openBelow` is open. */
export function expandedForLevel(folders: readonly TreeFolder[], openBelow: number): Set<string> {
  const out = new Set<string>();
  const walk = (list: readonly TreeFolder[]) => {
    for (const f of list) {
      if (f.depth < openBelow) out.add(f.path);
      walk(f.folders);
    }
  };
  walk(folders);
  return out;
}
