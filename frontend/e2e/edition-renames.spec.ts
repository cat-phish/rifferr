import { existsSync } from "node:fs";
import { join } from "node:path";
import { expect, test } from "@playwright/test";
import { trustWorkflow } from "./trust";

test("EDITION_RENAMES_3 EDITION_RENAMES_5 EDITION_RENAMES_7 rename the library copy at the move, then undo", async ({
  page,
}) => {
  const artist = join(process.env.RIFFERR_E2E_LIBRARY ?? "", "Edition Band");
  await page.goto(`/auth/exchange?token=${process.env.RIFFERR_E2E_TOKEN ?? ""}`);
  await page
    .getByRole("navigation")
    .getByRole("link", { name: /^Workflows/ })
    .first()
    .click();
  await page.getByRole("main").getByRole("link", { name: "Edit workflows" }).click();
  await page.getByRole("main").getByRole("link", { name: "edition-flow" }).click();
  await trustWorkflow(page);
  await page
    .getByRole("textbox", { name: /inbox/ })
    .fill(process.env.RIFFERR_E2E_EDITIONS_INBOX ?? "");
  await page.getByRole("button", { name: "Start run" }).click();
  await expect(page).toHaveURL(/\/runs\/[0-9A-Z]{26}\?profile=main$/);
  const runUrl = page.url();
  const waiting = page.getByTestId("waiting-review");
  await expect(waiting).toBeVisible({ timeout: 30_000 });
  await waiting.getByRole("link").click();

  // The Edition review: the library copy gets a suffix; nothing changes in the library yet.
  const review = page.getByTestId("edition-review");
  await expect(review).toBeVisible({ timeout: 30_000 });
  await review
    .getByLabel("Title suffix for Edition Band - Edition Album (in the library)")
    .fill(" (Original)");
  await review.getByRole("button", { name: "Apply renames" }).click();
  await expect(review).toHaveCount(0, { timeout: 30_000 });
  expect(existsSync(join(artist, "Edition Album"))).toBe(true);

  // The final move names the library copy's new title and folder and needs its own accept.
  await page.getByRole("tab", { name: /^final/ }).click();
  const warning = page.getByTestId("edition-rename-warning");
  await expect(warning).toContainText("“Edition Album” → “Edition Album (Original)”", {
    timeout: 30_000,
  });
  const item = page.getByTestId("queue-item").filter({ has: warning });
  // beets' %aunique{} keeps the album in its numbered folder until the copy is renamed.
  await expect(item.getByTestId("already-in-place")).toContainText("it may still move");
  await item.getByRole("button", { name: /rename 1 library album\(s\)/i }).click();
  await expect
    .poll(() => existsSync(join(artist, "Edition Album (Original)")), { timeout: 30_000 })
    .toBe(true);
  // The run's album takes the plain folder the copy left.
  await expect
    .poll(() => existsSync(join(artist, "Edition Album")), { timeout: 30_000 })
    .toBe(true);

  // Undo the run: the library copy gets its title and folder back.
  await page.goto(runUrl);
  await expect(page.getByTestId("step-final")).toContainText("succeeded", { timeout: 30_000 });
  await page.getByRole("button", { name: "Undo this run" }).click();
  await page.getByRole("button", { name: "Undo", exact: true }).click();
  await expect(page.getByTestId("undo-report")).toContainText("Undone", { timeout: 30_000 });
  await expect
    .poll(() => existsSync(join(artist, "Edition Album (Original)")), { timeout: 30_000 })
    .toBe(false);
  expect(existsSync(join(artist, "Edition Album"))).toBe(true);
});
