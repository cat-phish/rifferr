import { existsSync } from "node:fs";
import { trustWorkflow } from "./trust";
import { join } from "node:path";
import { expect, test } from "@playwright/test";

test("LIBRARY_MOVE_16 a move waits for review with old and new folders; accepting moves the album", async ({
  page,
}) => {
  const token = process.env.RIFFERR_E2E_TOKEN ?? "";
  const inbox = process.env.RIFFERR_E2E_MOVES_INBOX ?? "";
  const library = process.env.RIFFERR_E2E_MOVED_LIBRARY ?? "";
  const src = join(inbox, "Move Sessions");
  const dst = join(library, "Move Artist", "Move Sessions");
  await page.goto(`/auth/exchange?token=${token}`);

  await page
    .getByRole("navigation")
    .getByRole("link", { name: /^Workflows/ })
    .first()
    .click();
  await page.getByRole("main").getByRole("link", { name: "Edit workflows" }).click();
  await page.getByRole("main").getByRole("link", { name: "move-flow" }).click();
  await trustWorkflow(page);
  await page.getByRole("textbox", { name: /inbox/ }).fill(inbox);
  await page.getByRole("textbox", { name: /library/ }).fill(library);
  await page.getByRole("button", { name: "Start run" }).click();
  await expect(page).toHaveURL(/\/runs\/[0-9A-Z]{26}\?profile=main$/);

  // Nothing moves before review (LIBRARY-MOVE-1: apply defaults to review).
  await expect(page.getByTestId("waiting-review")).toBeVisible({ timeout: 30_000 });
  await page.getByTestId("waiting-review").getByRole("link").first().click();
  // The whole queue item: its actions sit in the header row (UI-REFRESH-10).
  const item = page
    .locator("[data-testid=queue-item]")
    .filter({ has: page.getByTestId("file-changeset") });
  await expect(item.getByTestId("old-folder")).toHaveText(src);
  await expect(item.getByTestId("new-folder")).toHaveText(dst);
  // The album check: its show fields above the files (LIBRARY-MOVE-18).
  const check = item.getByTestId("album-check");
  await expect(check.getByTestId("album-check-album")).toContainText("Move Sessions");
  await expect(check.getByTestId("album-check-items")).toContainText("First");
  await expect(check.getByRole("button", { name: "Change cover" })).toBeVisible();
  await item.getByRole("button", { name: /^Show the \d+ files?$/ }).click();
  await expect(item.getByTestId("file-stamp")).toContainText("date_added");
  const rows = item.getByTestId("file-effect");
  await expect(rows).toHaveCount(3);
  await expect(rows.nth(0).getByTestId("old-name")).toHaveText("01 First.flac");
  await expect(rows.nth(0).getByTestId("new-name")).toHaveText("01. First.flac");
  await expect(item.locator('[data-kind="artifact"]').getByTestId("new-name")).toHaveText(
    "rip.log",
  );
  expect(existsSync(join(src, "01 First.flac"))).toBe(true);

  // The header's button: a card taller than 600 px repeats it at the bottom (REVIEW-QUEUE-20).
  await item.getByTestId("item-actions").getByRole("button", { name: "Move album" }).click();
  await expect(item).toBeHidden({ timeout: 30_000 });
  await page.goBack();
  await expect(page.getByTestId("waiting-review")).toBeHidden({ timeout: 30_000 });
  expect(existsSync(join(dst, "01. First.flac"))).toBe(true);
  expect(existsSync(join(dst, "rip.log"))).toBe(true);
  expect(existsSync(join(src, "01 First.flac"))).toBe(false);
});

test("EDITION_RENAMES_9 rename and retry from a move conflict, either album", async ({ page }) => {
  const token = process.env.RIFFERR_E2E_TOKEN ?? "";
  const inbox = process.env.RIFFERR_E2E_CONFLICTS_INBOX ?? "";
  const library = process.env.RIFFERR_E2E_CONFLICTS_LIBRARY ?? "";
  const folder = (album: string) => join(library, "Clash Artist", album);
  await page.goto(`/auth/exchange?token=${token}`);
  const origin = new URL(page.url()).origin;

  async function run(copy: string, state: string): Promise<string> {
    const started = await page.request.post("/api/runs", {
      data: {
        profile: "main",
        workflow: "conflict-flow",
        vars: { inbox: join(inbox, copy), library },
      },
      headers: { Origin: origin },
    });
    expect(started.status(), await started.text()).toBe(201);
    const { id } = (await started.json()) as { id: string };
    await expect
      .poll(
        async () => {
          const r = await page.request.get(`/api/runs/${id}?profile=main`);
          return ((await r.json()) as { state: string }).state;
        },
        { timeout: 30_000 },
      )
      .toBe(state);
    return id;
  }

  async function card(runId: string) {
    await page.goto(`/review?profile=main&run=${runId}`);
    const item = page.getByTestId("move-conflict");
    await expect(item).toBeVisible({ timeout: 30_000 });
    return item;
  }

  // The first copy moves in; the second finds its folder taken.
  await run("One", "succeeded");
  expect(existsSync(join(folder("Clash Sessions"), "01. First.flac"))).toBe(true);
  const second = await run("Two", "waiting_review");
  let item = await card(second);
  const own = item.getByLabel("This album's title");
  await expect(own).toHaveValue("Clash Sessions");
  await expect(item.getByLabel(/^Title of the album in the way/)).toHaveValue("Clash Sessions");
  await own.fill("Clash Sessions (Deluxe)");
  await item.getByRole("button", { name: "Rename this album and retry" }).click();
  // The button was the review: no tag or move review follows.
  await expect
    .poll(() => existsSync(join(folder("Clash Sessions (Deluxe)"), "01. First.flac")), {
      timeout: 30_000,
    })
    .toBe(true);
  await expect
    .poll(async () => {
      const r = await page.request.get(`/api/runs/${second}?profile=main`);
      return ((await r.json()) as { state: string }).state;
    })
    .toBe("succeeded");

  // A third copy: this time the album in the way gets the new title and moves first.
  const third = await run("Three", "waiting_review");
  item = await card(third);
  await item.getByLabel(/^Title of the album in the way/).fill("Clash Sessions (First Press)");
  await item.getByRole("button", { name: "Rename the album in the way and retry" }).click();
  await expect
    .poll(() => existsSync(join(folder("Clash Sessions (First Press)"), "01. First.flac")), {
      timeout: 30_000,
    })
    .toBe(true);
  await expect
    .poll(async () => {
      const r = await page.request.get(`/api/runs/${third}?profile=main`);
      return ((await r.json()) as { state: string }).state;
    })
    .toBe("succeeded");
  expect(existsSync(join(folder("Clash Sessions"), "01. First.flac"))).toBe(true);

  // A fourth copy renamed onto a title whose folder is taken too: the card stays.
  const fourth = await run("Four", "waiting_review");
  item = await card(fourth);
  await item.getByLabel("This album's title").fill("Clash Sessions (Deluxe)");
  await item.getByRole("button", { name: "Rename this album and retry" }).click();
  item = page.getByTestId("move-conflict");
  await expect(async () => {
    await page.reload();
    await expect(item).toContainText("Retried 1×, still conflicting.", { timeout: 2_000 });
  }).toPass({ timeout: 30_000 });
  await expect(item.getByLabel("This album's title")).toHaveValue("Clash Sessions (Deluxe)");
  await expect(item.getByTestId("move-folders")).toContainText(folder("Clash Sessions (Deluxe)"));
  // Leave the queue empty for the specs that count it.
  await item.getByRole("button", { name: "Fail album" }).click();
  await expect(item).toBeHidden({ timeout: 30_000 });
});
