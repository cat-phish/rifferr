import { expect, test } from "vitest";
import type { FileEffect } from "./fileTree";
import { buildDestinationTree, cycleStops, expandedForLevel } from "./fileTree";

const SHA = "0".repeat(64);

function effect(kind: FileEffect["kind"], dst: string): FileEffect {
  return {
    target: { scope: kind === "item" ? "item" : "album", id: "x" },
    kind,
    src: `/staging/${dst.split("/").pop() ?? "f"}`,
    dst,
    mode: "move",
    size: 10,
    sha256: SHA,
    state: "planned",
  };
}

test("LIBRARY_MOVE_16a builds a single-album tree preserving artist, album and subfolders", () => {
  const tree = buildDestinationTree([
    {
      itemId: "cs1",
      files: [
        effect("item", "/music/library/Beatles, The/(1969) Abbey Road [FLAC]/02. Something.flac"),
        effect(
          "item",
          "/music/library/Beatles, The/(1969) Abbey Road [FLAC]/Disc 2/01. Here Comes.flac",
        ),
        effect("art", "/music/library/Beatles, The/(1969) Abbey Road [FLAC]/cover.jpg"),
        effect("artifact", "/music/library/Beatles, The/(1969) Abbey Road [FLAC]/Art/back.jpg"),
      ],
    },
  ]);
  expect(tree.root).toBe("/music/library");
  expect(tree.albumCount).toBe(1);
  expect(tree.fileCount).toBe(4);
  expect(tree.maxDepth).toBe(2);
  expect(tree.folders.map((f) => f.name)).toEqual(["Beatles, The"]);
  const artist = tree.folders[0];
  expect(artist).toBeDefined();
  expect(artist?.depth).toBe(0);
  expect(artist?.folders.map((f) => f.name)).toEqual(["(1969) Abbey Road [FLAC]"]);
  const album = artist?.folders[0];
  expect(album?.depth).toBe(1);
  expect(album?.itemId).toBe("cs1");
  expect(album?.folders.map((f) => f.name)).toEqual(["Art", "Disc 2"]);
  expect(album?.files.map((f) => [f.name, f.kind])).toEqual([
    ["02. Something.flac", "item"],
    ["cover.jpg", "art"],
  ]);
});

test("LIBRARY_MOVE_16b merges multiple albums alphabetically and cycles expansion depths", () => {
  const tree = buildDestinationTree([
    {
      itemId: "cs2",
      files: [
        effect("item", "/music/library/ᐧCollaborations/A ∕ B -- Duet (2020) [FLAC]/01. Song.flac"),
      ],
    },
    {
      itemId: "cs1",
      files: [
        effect("item", "/music/library/Beatles, The/(1969) Abbey Road [FLAC]/01. Come.flac"),
        effect("artifact", "/music/library/Beatles, The/(1969) Abbey Road [FLAC]/Art/scan.jpg"),
      ],
    },
    {
      itemId: "cs3",
      files: [
        effect("item", "/music/library/Beatles, The/(1967) Sgt. Pepper [FLAC]/01. Intro.flac"),
      ],
    },
  ]);
  expect(tree.root).toBe("/music/library");
  expect(tree.albumCount).toBe(3);
  expect(tree.fileCount).toBe(4);
  expect(tree.folders.map((f) => [f.name, f.albumCount, f.fileCount])).toEqual([
    ["Beatles, The", 2, 3],
    ["ᐧCollaborations", 1, 1],
  ]);
  const beatles = tree.folders[0];
  expect(beatles?.folders.map((f) => [f.name, f.itemId])).toEqual([
    ["(1967) Sgt. Pepper [FLAC]", "cs3"],
    ["(1969) Abbey Road [FLAC]", "cs1"],
  ]);

  const stops = cycleStops(tree.maxDepth);
  expect(stops.map((s) => s.label)).toEqual(["Collapsed", "Artists", "Albums", "All files"]);
  expect([...expandedForLevel(tree.folders, stops[0]?.openBelow ?? 0)]).toEqual([]);
  expect([...expandedForLevel(tree.folders, stops[1]?.openBelow ?? 0)].sort()).toEqual([
    "/music/library/Beatles, The",
    "/music/library/ᐧCollaborations",
  ]);
  expect([...expandedForLevel(tree.folders, stops[2]?.openBelow ?? 0)]).toHaveLength(5);
  expect([...expandedForLevel(tree.folders, stops[3]?.openBelow ?? 0)]).toHaveLength(6);
});

test("LIBRARY_MOVE_16b skips Albums stop when no album has subfolders", () => {
  expect(cycleStops(1).map((s) => s.label)).toEqual(["Collapsed", "Artists", "All files"]);
  expect(cycleStops(0).map((s) => s.label)).toEqual(["Collapsed", "All files"]);
});
