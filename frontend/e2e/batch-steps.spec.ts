import { expect, test, type Page } from "@playwright/test";
import { trustWorkflow } from "./trust";

async function startRun(page: Page, inbox: string): Promise<string> {
  await page.goto("/workflow-files?profile=main");
  await page.getByRole("main").getByRole("link", { name: "batch-flow" }).click();
  await trustWorkflow(page);
  await page.getByRole("textbox", { name: /inbox/ }).fill(inbox);
  await page.getByRole("button", { name: "Start run" }).click();
  await expect(page).toHaveURL(/\/runs\/[0-9A-Z]{26}\?profile=main$/);
  return page.url();
}

test("BATCH_STEPS_19 albums from two runs wait at a batch step until Run now", async ({ page }) => {
  const token = process.env.RIFFERR_E2E_TOKEN ?? "";
  const inbox = process.env.RIFFERR_E2E_BATCH_INBOX ?? "";
  await page.goto(`/auth/exchange?token=${token}`);
  // "Twelve Tracks" waits for review before any album parks. With an empty review queue the
  // batch would start at once (BATCH-STEPS-8), and whether earlier specs left a review pending
  // made this test flaky (B-239).
  await startRun(page, `${inbox}/hold`);
  await expect(page.getByTestId("waiting-review")).toBeVisible({ timeout: 30_000 });
  const first = await startRun(page, `${inbox}/one`);
  const lanes = page.getByTestId("lanes");
  await expect(lanes.getByRole("row").filter({ hasText: "Fixture Album" })).toContainText(
    "waiting",
    { timeout: 30_000 },
  );
  const second = await startRun(page, `${inbox}/two`);
  await expect(lanes.getByRole("row").filter({ hasText: "Fixture Single" })).toContainText(
    "waiting",
    { timeout: 30_000 },
  );

  // The review queue is busy, so the batch waits for its idle time.
  await page.goto("/workflows/batch-flow?profile=main&stage=rg");
  const line = page.getByTestId("batch-text");
  await expect(line).toHaveText("Waiting for batch: rg, 2 albums, runs after 1h with no changes", {
    timeout: 30_000,
  });
  await page.getByTestId("batch-run-now").click();
  await expect(line).toBeHidden({ timeout: 30_000 });

  // Both albums ran the batch step and reached final-move.
  for (const [url, album] of [
    [first, "Fixture Album"],
    [second, "Fixture Single"],
  ]) {
    await page.goto(url);
    await expect(lanes.getByRole("row").filter({ hasText: album })).toContainText("done", {
      timeout: 30_000,
    });
  }
  await page.goto(first);
  await expect(page.getByTestId("step-final-move")).toContainText("succeeded");

  // Leave nothing waiting for other tests: reject the held album.
  await page.goto("/workflows/batch-flow?profile=main&stage=hold");
  const gate = page.locator('[data-testid=queue-item][data-kind="gate"]');
  await expect(gate).toContainText("Hold Twelve Tracks");
  await gate.getByRole("button", { name: "Reject" }).click();
  await expect(gate).toBeHidden({ timeout: 30_000 });
});
