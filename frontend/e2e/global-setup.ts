/**
 * Prepares a throwaway Rifferr install and starts `rifferr serve` on it.
 * Everything (config, data, runtime dir, beets config, library, inbox) lives in a temp
 * folder: no real music or beets config is touched (AGENTS.md testing rules).
 */
import { type ChildProcess, execFileSync, spawn } from "node:child_process";
import {
  cpSync,
  existsSync,
  mkdirSync,
  mkdtempSync,
  readFileSync,
  readdirSync,
  rmSync,
  writeFileSync,
} from "node:fs";
import { createServer } from "node:http";
import type { AddressInfo } from "node:net";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { E2E_PORT } from "../playwright.config";

const here = dirname(fileURLToPath(import.meta.url));
const repo = resolve(here, "..", "..");
const backend = join(repo, "backend");
const uv = process.env.UV ?? "uv";

export default async function globalSetup(): Promise<() => Promise<void>> {
  const root = mkdtempSync(join(tmpdir(), "rifferr-e2e-"));
  const dirs = {
    config: join(root, "config"),
    data: join(root, "data"),
    run: join(root, "run"),
    beets: join(root, "beets"),
    library: join(root, "library"),
    inbox: join(root, "inbox"),
    lanes: join(root, "lanes-inbox"),
    imports: join(root, "imports-inbox"),
    refresh: join(root, "refresh-inbox"),
    cleanup: join(root, "cleanup-inbox"),
    watched: join(root, "watched"),
    dashboard: join(root, "dashboard-inbox"),
    covers: join(root, "covers-inbox"),
    choices: join(root, "choices-inbox"),
    groups: join(root, "groups-inbox"),
    ai: join(root, "ai-inbox"),
    moves: join(root, "moves-inbox"),
    moved: join(root, "moved-library"),
    conflicts: join(root, "conflicts-inbox"),
    conflicted: join(root, "conflicts-library"),
    variants: join(root, "variants-inbox"),
    editions: join(root, "editions-inbox"),
    keep: join(root, "keep-inbox"),
    keepCancel: join(root, "keep-cancel-inbox"),
    scope: join(root, "scope-inbox"),
    audio: join(root, "audio-inbox"),
    batch: join(root, "batch-inbox"),
    home: join(root, "home"),
  };
  for (const d of Object.values(dirs)) mkdirSync(d, { recursive: true, mode: 0o700 });
  writeFileSync(
    join(dirs.beets, "config.yaml"),
    [
      `directory: ${dirs.library}`,
      `library: ${join(dirs.beets, "library.db")}`,
      // A fixture metadata source instead of MusicBrainz (F-IMPORT-UI): no network.
      `pluginpath: ['${join(backend, "tests", "backends", "beets", "beetsplug")}']`,
      "plugins: [rifferrfixture]",
      "threaded: no",
      "create_backup_before_migrations: no",
      "import:",
      "  autotag: no",
      "  copy: yes",
      "  write: no",
      // F-ARTIST-VARIANTS e2e: variant spellings of an album artist.
      "rifferr:",
      "  artist_variants: artist-variants.yaml",
      // F-CHOICE-SCOPE e2e: tracks with a holiday word in the title.
      "  album_facts:",
      "    xmas_hits: 'title::(?i)christmas'",
      "",
    ].join("\n"),
  );
  writeFileSync(
    join(dirs.beets, "artist-variants.yaml"),
    'fields: [albumartist]\nequivalent: [[" & ", " and "]]\nmemory: artist-variants-memory.yaml\n',
  );
  cpSync(
    join(backend, "tests", "fixtures", "audio", "album-flac"),
    join(dirs.variants, "album-flac"),
    { recursive: true },
  );
  cpSync(
    join(backend, "tests", "fixtures", "audio", "album-flac"),
    join(dirs.inbox, "album-flac"),
    {
      recursive: true,
    },
  );
  // Three albums by one album artist for the grouped choice test (CHOICE-GROUPS-11).
  for (const fixture of ["album-flac", "single-mp3", "single-m4a"]) {
    cpSync(join(backend, "tests", "fixtures", "audio", fixture), join(dirs.groups, fixture), {
      recursive: true,
    });
  }
  // Two albums in one folder for the lanes test (LANES-15).
  for (const fixture of ["album-flac", "single-mp3"]) {
    cpSync(join(backend, "tests", "fixtures", "audio", fixture), join(dirs.lanes, fixture), {
      recursive: true,
    });
  }
  // Two albums that both wait for an import decision (F-UI-REFRESH UI-REFRESH-17).
  for (const fixture of ["album-flac", "single-mp3"]) {
    cpSync(join(backend, "tests", "fixtures", "audio", fixture), join(dirs.refresh, fixture), {
      recursive: true,
    });
  }
  // One album for the import decisions test; its release is found only by ID.
  cpSync(
    join(backend, "tests", "fixtures", "audio", "album-flac"),
    join(dirs.imports, "album-flac"),
    {
      recursive: true,
    },
  );
  const releases = join(root, "releases.json");
  writeFileSync(
    releases,
    JSON.stringify([
      {
        album_id: "e2e-release",
        album: "Found By ID",
        artist: "Fixture Artist",
        search: false,
        tracks: [
          { title: "First", length: 0.5 },
          { title: "Second", length: 0.5 },
        ],
      },
    ]),
  );
  const env = {
    ...process.env,
    HOME: dirs.home,
    RIFFERR_CONFIG_DIR: dirs.config,
    RIFFERR_DATA_DIR: dirs.data,
    XDG_RUNTIME_DIR: dirs.run,
    BEETSDIR: dirs.beets,
    RIFFERR_FIXTURE_RELEASES: releases,
  };
  const rifferr = (...args: string[]): string =>
    execFileSync(uv, ["run", "--project", backend, "rifferr", ...args], { env, encoding: "utf8" });
  rifferr("profile", "create", "main", "--beetsdir", dirs.beets);
  // The e2e beets config loads test plugins (pluginpath): it runs code, so trust it (SEC-62).
  rifferr("trust-config", "main", "--yes");
  // An album already in the library, for the tag-script preview (TAGSCRIPT-22). Its album
  // name differs from the inbox copy, so the two-step import isn't a duplicate.
  const library = join(root, "preimport");
  cpSync(join(backend, "tests", "fixtures", "audio", "album-flac"), join(library, "album-flac"), {
    recursive: true,
  });
  execFileSync(
    uv,
    [
      "run",
      "--project",
      backend,
      "beet",
      "import",
      "-q",
      "--set",
      "album=Preview Sessions",
      "--set",
      "albumtype=ep",
      join(library, "album-flac"),
    ],
    { env, encoding: "utf8" },
  );
  // An album by "Variant & Band" in the library; variants-flow imports "Variant and Band"
  // (F-ARTIST-VARIANTS ARTIST-VARIANTS-17).
  const variantOld = join(root, "variant-old");
  cpSync(
    join(backend, "tests", "fixtures", "audio", "album-flac"),
    join(variantOld, "album-flac"),
    {
      recursive: true,
    },
  );
  execFileSync(
    uv,
    [
      "run",
      "--project",
      backend,
      "beet",
      "import",
      "-q",
      "--set",
      "albumartist=Variant & Band",
      "--set",
      "album=Variant Old",
      join(variantOld, "album-flac"),
    ],
    { env, encoding: "utf8" },
  );
  // "Edition Band - Edition Album" in the library; edition-flow imports another copy
  // (F-EDITION-RENAMES EDITION-RENAMES-7).
  const editionOld = join(root, "edition-old", "album-flac");
  cpSync(join(backend, "tests", "fixtures", "audio", "album-flac"), editionOld, {
    recursive: true,
  });
  execFileSync(
    uv,
    [
      "run",
      "--project",
      backend,
      "beet",
      "import",
      "-q",
      "--set",
      "albumartist=Edition Band",
      "--set",
      "album=Edition Album",
      editionOld,
    ],
    { env, encoding: "utf8" },
  );
  // "Keep Band - Keep Album" and "Keep Band - Cancel Album" in the library, with their
  // tags written, and a copy of each in its own inbox: beets sees a duplicate and asks, for
  // Keep both and the Edition review after it (F-EDITION-RENAMES EDITION-RENAMES-4).
  for (const [album, inbox] of [
    ["Keep Album", dirs.keep],
    ["Cancel Album", dirs.keepCancel],
  ] as const) {
    const src = join(root, "keep-old", album);
    cpSync(join(backend, "tests", "fixtures", "audio", "album-flac"), src, { recursive: true });
    const beet = (...args: string[]) =>
      execFileSync(uv, ["run", "--project", backend, "beet", ...args], { env, encoding: "utf8" });
    beet("import", "-q", "--set", "albumartist=Keep Band", "--set", `album=${album}`, src);
    beet("write", "albumartist:Keep Band", `album:${album}`); // the config says write: no
    const path = beet("ls", "-a", "-f", "$path", "albumartist:Keep Band", `album:${album}`).trim();
    cpSync(path, join(inbox, "album-flac"), { recursive: true });
  }
  // Two "Culture Shock" albums in the library, for the bulk edit that moves files
  // (F-LIBRARY-HUB LIBRARY-HUB-17 .. -21), and the library.move step whose folder rules
  // it uses. The test sets ui.move_with itself and restores profile.yaml afterwards.
  for (const name of ["Shock One", "Shock Two"]) {
    const src = join(root, "hub-move", name);
    cpSync(join(backend, "tests", "fixtures", "audio", "album-flac"), src, { recursive: true });
    execFileSync(
      uv,
      [
        "run",
        "--project",
        backend,
        "beet",
        "import",
        "-q",
        "--set",
        "albumartist=Culture Shock",
        "--set",
        "albumtype=single",
        "--set",
        `album=${name}`,
        src,
      ],
      { env, encoding: "utf8" },
    );
  }
  writeFileSync(
    join(dirs.config, "profiles", "main", "workflows", "hub-paths.yaml"),
    readFileSync(join(here, "hub-paths.yaml"), "utf8").replace("HUB_LIBRARY_DIR", dirs.library),
  );
  // Cover picker (F-COVER-PICKER e2e): only the local provider, so no
  // network; an album in the library with an image in its folder, and one to import.
  const profileYaml = join(dirs.config, "profiles", "main", "profile.yaml");
  writeFileSync(
    profileYaml,
    readFileSync(profileYaml, "utf8") +
      "covers:\n  providers:\n    - name: local\n      weight: 1\n" +
      // Duplicate import cards get the Edition panel (F-EDITION-COMPARE).
      "editions:\n  rules: rules/editions.yaml\n",
  );
  const coverAlbum = join(root, "cover-album");
  cpSync(
    join(backend, "tests", "fixtures", "audio", "album-flac"),
    join(coverAlbum, "album-flac"),
    {
      recursive: true,
    },
  );
  execFileSync(
    uv,
    [
      "run",
      "--project",
      backend,
      "beet",
      "import",
      "-q",
      "--set",
      "album=Cover Sessions",
      join(coverAlbum, "album-flac"),
    ],
    { env, encoding: "utf8" },
  );
  const coverFolder = findDir(dirs.library, "Cover Sessions");
  writeFileSync(join(coverFolder, "folder.jpg"), jpegHeader(800, 800));
  // The next import uses the same artist and a different album name.
  const coverReviewFolder = join(dirname(coverFolder), "Cover Review");
  mkdirSync(coverReviewFolder, { recursive: true });
  writeFileSync(join(coverReviewFolder, "back.jpg"), jpegHeader(128, 128));
  cpSync(
    join(backend, "tests", "fixtures", "audio", "album-flac"),
    join(dirs.covers, "album-flac"),
    {
      recursive: true,
    },
  );
  cpSync(
    join(here, "cover-flow.yaml"),
    join(dirs.config, "profiles", "main", "workflows", "cover-flow.yaml"),
  );
  // AI suggestions (F-AI-SUGGEST e2e): an OpenAI-compatible stub on localhost, so no
  // network; an album whose genre bucket is chosen with Ask AI.
  const aiStub = await startAIStub();
  writeFileSync(
    profileYaml,
    readFileSync(profileYaml, "utf8") +
      "ai:\n  providers:\n    - name: stub\n      type: openai-compatible\n" +
      `      model: stub-1\n      base_url: http://127.0.0.1:${String(aiStub.port)}/v1\n`,
  );
  mkdirSync(join(dirs.config, "profiles", "main", "rules"), { recursive: true });
  writeFileSync(
    join(dirs.config, "profiles", "main", "rules", "ai-genres.yaml"),
    "target: genrebucket\nrules:\n" +
      "  - label: Punk\n    description: Fast and loud.\n    when: 'albumartist:GBH'\n" +
      "    actions: [{ set: { genrebucket: Punk } }]\n" +
      "  - label: Metal\n    when: 'albumartist:Slayer'\n" +
      "    actions: [{ set: { genrebucket: Metal } }]\n",
  );
  cpSync(
    join(here, "ai-flow.yaml"),
    join(dirs.config, "profiles", "main", "workflows", "ai-flow.yaml"),
  );
  cpSync(join(backend, "tests", "fixtures", "audio", "album-flac"), join(dirs.ai, "album-flac"), {
    recursive: true,
  });
  cpSync(
    join(here, "variants-flow.yaml"),
    join(dirs.config, "profiles", "main", "workflows", "variants-flow.yaml"),
  );
  cpSync(
    join(here, "edition-flow.yaml"),
    join(dirs.config, "profiles", "main", "workflows", "edition-flow.yaml"),
  );
  cpSync(
    join(here, "edition-keep-flow.yaml"),
    join(dirs.config, "profiles", "main", "workflows", "edition-keep-flow.yaml"),
  );
  // Edition rules without folder facts (the beets config here has none).
  writeFileSync(
    join(dirs.config, "profiles", "main", "rules", "editions.yaml"),
    'suffix: " ({label})"\nsignals:\n  - name: remaster\n    label: Remaster\n' +
      "    when: { folder: '(?i)remaster' }\n",
  );
  cpSync(
    join(backend, "tests", "fixtures", "audio", "album-flac"),
    join(dirs.editions, "album-flac"),
    { recursive: true },
  );
  // An album whose kind and release date are chosen in review (S-TAGS-CHOOSE).
  cpSync(
    join(here, "choose-flow.yaml"),
    join(dirs.config, "profiles", "main", "workflows", "choose-flow.yaml"),
  );
  cpSync(
    join(backend, "tests", "fixtures", "audio", "album-flac"),
    join(dirs.choices, "album-flac"),
    {
      recursive: true,
    },
  );

  // Two albums whose choice cards each get a player (F-REVIEW-AUDIO).
  cpSync(
    join(here, "audio-flow.yaml"),
    join(dirs.config, "profiles", "main", "workflows", "audio-flow.yaml"),
  );
  for (const folder of ["album-flac", "album-flac-2"]) {
    cpSync(join(backend, "tests", "fixtures", "audio", "album-flac"), join(dirs.audio, folder), {
      recursive: true,
    });
  }

  // Two runs that park albums at a batch step (F-BATCH-STEPS): one album in `one` and one in
  // `two`. A run of `hold` first, whose album a review gate holds, keeps the review queue busy
  // so the batch waits (BATCH-STEPS-8; B-239).
  cpSync(
    join(here, "batch-flow.yaml"),
    join(dirs.config, "profiles", "main", "workflows", "batch-flow.yaml"),
  );
  for (const [folder, fixture] of [
    ["one", "album-flac"],
    ["two", "single-mp3"],
    ["hold", "album-12-mp3"],
  ]) {
    cpSync(
      join(backend, "tests", "fixtures", "audio", fixture),
      join(dirs.batch, folder, fixture),
      {
        recursive: true,
      },
    );
  }

  // A 12-track album with one holiday title (F-CHOICE-SCOPE).
  cpSync(
    join(here, "scope-flow.yaml"),
    join(dirs.config, "profiles", "main", "workflows", "scope-flow.yaml"),
  );
  cpSync(
    join(backend, "tests", "fixtures", "audio", "album-12-mp3"),
    join(dirs.scope, "album-12-mp3"),
    {
      recursive: true,
    },
  );

  cpSync(
    join(repo, "examples", "workflows", "two-step.yaml"),
    join(dirs.config, "profiles", "main", "workflows", "two-step.yaml"),
  );
  cpSync(
    join(here, "review-flow.yaml"),
    join(dirs.config, "profiles", "main", "workflows", "review-flow.yaml"),
  );
  cpSync(
    join(here, "in-place-flow.yaml"),
    join(dirs.config, "profiles", "main", "workflows", "in-place-flow.yaml"),
  );
  cpSync(
    join(here, "import-flow.yaml"),
    join(dirs.config, "profiles", "main", "workflows", "import-flow.yaml"),
  );
  cpSync(
    join(here, "groups-flow.yaml"),
    join(dirs.config, "profiles", "main", "workflows", "groups-flow.yaml"),
  );
  cpSync(
    join(here, "memory-flow.yaml"),
    join(dirs.config, "profiles", "main", "workflows", "memory-flow.yaml"),
  );
  // Two Rock choices remembered for the memory flow's album artist (F-CHOICE-MEMORY).
  writeFileSync(
    join(dirs.config, "profiles", "main", "rules", "memory-flow.yaml"),
    "remembered:\n  Memory Artist: {Rock: 2}\n",
  );
  cpSync(
    join(here, "lanes-flow.yaml"),
    join(dirs.config, "profiles", "main", "workflows", "lanes-flow.yaml"),
  );
  cpSync(
    join(here, "retry-flow.yaml"),
    join(dirs.config, "profiles", "main", "workflows", "retry-flow.yaml"),
  );
  // An album imported in place, then moved after review (S-LIBRARY-MOVE).
  cpSync(
    join(here, "move-flow.yaml"),
    join(dirs.config, "profiles", "main", "workflows", "move-flow.yaml"),
  );
  cpSync(
    join(backend, "tests", "fixtures", "audio", "album-flac"),
    join(dirs.moves, "Move Sessions"),
    {
      recursive: true,
    },
  );
  writeFileSync(join(dirs.moves, "Move Sessions", "rip.log"), "log");
  // Copies of one album that all want the same library folder (F-EDITION-RENAMES).
  const conflictFlow = join(dirs.config, "profiles", "main", "workflows", "conflict-flow.yaml");
  cpSync(join(here, "conflict-flow.yaml"), conflictFlow);
  for (const copy of ["One", "Two", "Three", "Four"]) {
    cpSync(join(backend, "tests", "fixtures", "audio", "album-flac"), join(dirs.conflicts, copy), {
      recursive: true,
    });
  }
  // A workflow that calls another one (S-SUBWORKFLOW).
  for (const name of ["call-flow.yaml", "call-shared.yaml"]) {
    cpSync(join(here, name), join(dirs.config, "profiles", "main", "workflows", name));
  }
  // Leftovers for the folder cleanup test (S-FILES-CLEANUP).
  cpSync(
    join(here, "cleanup-flow.yaml"),
    join(dirs.config, "profiles", "main", "workflows", "cleanup-flow.yaml"),
  );
  mkdirSync(join(dirs.cleanup, "Album"), { recursive: true });
  writeFileSync(join(dirs.cleanup, "Album", "info.nfo"), "nfo");
  writeFileSync(join(dirs.cleanup, "Album", "notes.txt"), "notes");

  // A watched folder for the triggers test (TRIGGERS-9); its path is only known here.
  writeFileSync(
    join(dirs.config, "profiles", "main", "workflows", "watch-flow.yaml"),
    readFileSync(join(here, "watch-flow.yaml"), "utf8").replace("WATCHED", dirs.watched),
  );

  // A watched, trusted folder for the dashboard test (F-DASHBOARD DASHBOARD-17).
  const dashboardFlow = join(dirs.config, "profiles", "main", "workflows", "dashboard-flow.yaml");
  writeFileSync(
    dashboardFlow,
    readFileSync(join(here, "dashboard-flow.yaml"), "utf8").replace(
      "DASHBOARD_FOLDER",
      dirs.dashboard,
    ),
  );
  rifferr("trust", dashboardFlow, "--yes");
  rifferr("trust", conflictFlow, "--yes");

  const server: ChildProcess = spawn(
    uv,
    ["run", "--project", backend, "rifferr", "serve", "--no-browser", "--port", String(E2E_PORT)],
    { env, stdio: ["ignore", "inherit", "inherit"] },
  );
  const tokenFile = join(dirs.run, "rifferr", `${String(E2E_PORT)}.token`);
  const deadline = Date.now() + 60_000;
  while (!existsSync(join(dirs.data, "server.json"))) {
    if (server.exitCode !== null)
      throw new Error(`rifferr serve exited with ${String(server.exitCode)}`);
    if (Date.now() > deadline) throw new Error("rifferr serve did not start");
    await new Promise((r) => setTimeout(r, 100));
  }
  process.env.RIFFERR_E2E_TOKEN = readFileSync(tokenFile, "utf8").trim();
  process.env.RIFFERR_E2E_INBOX = dirs.inbox;
  process.env.RIFFERR_E2E_LANES_INBOX = dirs.lanes;
  process.env.RIFFERR_E2E_RETRY_MARKER = join(root, "retry-broken");
  process.env.RIFFERR_E2E_IMPORTS_INBOX = dirs.imports;
  process.env.RIFFERR_E2E_REFRESH_INBOX = dirs.refresh;
  process.env.RIFFERR_E2E_CLEANUP_INBOX = dirs.cleanup;
  process.env.RIFFERR_E2E_WATCHED = dirs.watched;
  process.env.RIFFERR_E2E_DASHBOARD = dirs.dashboard;
  process.env.RIFFERR_E2E_COVERS_INBOX = dirs.covers;
  process.env.RIFFERR_E2E_CHOICES_INBOX = dirs.choices;
  process.env.RIFFERR_E2E_GROUPS_INBOX = dirs.groups;
  process.env.RIFFERR_E2E_AI_INBOX = dirs.ai;
  process.env.RIFFERR_E2E_MOVES_INBOX = dirs.moves;
  process.env.RIFFERR_E2E_MOVED_LIBRARY = dirs.moved;
  process.env.RIFFERR_E2E_CONFLICTS_INBOX = dirs.conflicts;
  process.env.RIFFERR_E2E_CONFLICTS_LIBRARY = dirs.conflicted;
  process.env.RIFFERR_E2E_VARIANTS_INBOX = dirs.variants;
  process.env.RIFFERR_E2E_EDITIONS_INBOX = dirs.editions;
  process.env.RIFFERR_E2E_KEEP_INBOX = dirs.keep;
  process.env.RIFFERR_E2E_KEEP_CANCEL_INBOX = dirs.keepCancel;
  process.env.RIFFERR_E2E_SCOPE_INBOX = dirs.scope;
  process.env.RIFFERR_E2E_BATCH_INBOX = dirs.batch;
  process.env.RIFFERR_E2E_AUDIO_INBOX = dirs.audio;
  process.env.RIFFERR_E2E_LIBRARY = dirs.library;
  process.env.RIFFERR_E2E_PROFILE_YAML = join(dirs.config, "profiles", "main", "profile.yaml");
  process.env.RIFFERR_E2E_FIXTURE = join(backend, "tests", "fixtures", "audio", "album-flac");

  return async () => {
    aiStub.close();
    server.kill("SIGTERM");
    await new Promise<void>((done) => {
      if (server.exitCode !== null) done();
      else
        server.once("exit", () => {
          done();
        });
    });
    rmSync(root, { recursive: true, force: true });
  };
}

/** The folder named ``name`` below ``root`` (beets' path format decides where). */
function findDir(root: string, name: string): string {
  for (const entry of readdirSync(root, { withFileTypes: true })) {
    if (!entry.isDirectory()) continue;
    const path = join(root, entry.name);
    if (entry.name === name) return path;
    try {
      return findDir(path, name);
    } catch {
      // not below this one
    }
  }
  throw new Error(`no folder ${name} below ${root}`);
}

/** A JPEG header with a size: enough for Rifferr's checks (magic bytes, SOF). */
function jpegHeader(width: number, height: number): Buffer {
  const app0 = Buffer.from([
    0xff, 0xe0, 0, 16, 0x4a, 0x46, 0x49, 0x46, 0, 1, 1, 0, 0, 1, 0, 1, 0, 0,
  ]);
  const sof = Buffer.from([
    0xff,
    0xc0,
    0,
    11,
    8,
    height >> 8,
    height & 0xff,
    width >> 8,
    width & 0xff,
    1,
    1,
    0x11,
    0,
  ]);
  return Buffer.concat([Buffer.from([0xff, 0xd8]), app0, sof, Buffer.from([0xff, 0xd9])]);
}

/** A local OpenAI-compatible chat server with one fixed answer (F-AI-SUGGEST e2e). */
async function startAIStub(): Promise<{ port: number; close: () => void }> {
  const answer = {
    suggestions: [
      { choice: "punk", confidence: 0.8, rationale: "A UK82 band." },
      { choice: "Street Punk", confidence: 0.4, rationale: "Close to street punk." },
    ],
  };
  const review = {
    summary: "Runs echo once per album; nothing leaves the machine.",
    steps: [{ step_id: "hello", explanation: "Prints hi." }],
    concerns: [{ step_id: "hello", severity: "info", text: "Runs a shell command." }],
  };
  const server = createServer((req, res) => {
    let body = "";
    req.on("data", (chunk: Buffer) => {
      body += chunk.toString();
    });
    req.on("end", () => {
      // The Settings page's Test connection (F-SETTINGS SETTINGS-7) asks for {"ok": true}.
      // The workflow safety review (F-AI-SAFETY-REVIEW) gets an explanation, and a
      // reviewer's question (F-REVIEW-ASK) a plain-text answer.
      const content = body.includes("connection test")
        ? { ok: true }
        : body.includes("music-import workflow file")
          ? review
          : body.includes("The person's question")
            ? { answer: "GBH are a UK82 band: second wave punk." }
            : answer;
      res.setHeader("content-type", "application/json");
      res.end(
        JSON.stringify({
          model: "stub-1",
          choices: [{ message: { role: "assistant", content: JSON.stringify(content) } }],
          usage: { prompt_tokens: 120, completion_tokens: 40 },
        }),
      );
    });
  });
  await new Promise<void>((done) => server.listen(0, "127.0.0.1", done));
  return {
    port: (server.address() as AddressInfo).port,
    close: () => {
      server.close();
    },
  };
}
