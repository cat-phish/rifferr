import { existsSync } from "node:fs";
import { join } from "node:path";
import { expect, type Page, test } from "@playwright/test";
import { trustWorkflow } from "./trust";

const artist = () => join(process.env.RIFFERR_E2E_LIBRARY ?? "", "Keep Band");

/** Start edition-keep-flow on ``inbox`` and open its duplicate import card. */
async function keepBoth(page: Page, inbox: string, suffixes: Record<string, string>) {
  await page.goto(`/auth/exchange?token=${process.env.RIFFERR_E2E_TOKEN ?? ""}`);
  await page
    .getByRole("navigation")
    .getByRole("link", { name: /^Workflows/ })
    .first()
    .click();
  await page.getByRole("main").getByRole("link", { name: "Edit workflows" }).click();
  await page.getByRole("main").getByRole("link", { name: "edition-keep-flow" }).click();
  await trustWorkflow(page);
  await page.getByRole("textbox", { name: /inbox/ }).fill(inbox);
  await page.getByRole("button", { name: "Start run" }).click();
  await expect(page).toHaveURL(/\/runs\/[0-9A-Z]{26}\?profile=main$/);
  const runUrl = page.url();
  const waiting = page.getByTestId("waiting-review");
  await expect(waiting).toBeVisible({ timeout: 30_000 });
  await waiting.getByRole("link").click();
  const panel = page.getByTestId("edition-panel");
  await expect(panel).toBeVisible({ timeout: 30_000 });
  for (const [name, suffix] of Object.entries(suffixes)) {
    await panel.getByRole("textbox", { name }).fill(suffix);
  }
  await page.getByRole("button", { name: "Keep both" }).click();
  return runUrl;
}

test("EDITION_RENAMES_4 Keep both suffixes fill the Edition review, rename at the move, undo", async ({
  page,
}) => {
  const runUrl = await keepBoth(page, process.env.RIFFERR_E2E_KEEP_INBOX ?? "", {
    "New folder": " (Vinyl)",
    "Keep Band - Keep Album (in the library)": " (CD)",
  });
  // The Edition review starts from what Keep both saved; no rename proposals were made.
  await page.getByRole("tab", { name: /^editions 1/ }).click({ timeout: 30_000 });
  const review = page.getByTestId("edition-review");
  await expect(review).toBeVisible({ timeout: 30_000 });
  await expect(review.getByLabel(/Title suffix for .*\(this run\)/)).toHaveValue(" (Vinyl)");
  await expect(review.getByLabel(/Title suffix for .*\(in the library\)/)).toHaveValue(" (CD)");
  await review.getByRole("button", { name: "Apply renames" }).click();
  await expect(review).toHaveCount(0, { timeout: 30_000 });
  expect(existsSync(join(artist(), "Keep Album"))).toBe(true);

  // The final move: the run album already has its new title; the library copy's rename
  // needs this card's own confirmation.
  await page.getByRole("tab", { name: /^final/ }).click();
  const warning = page.getByTestId("edition-rename-warning");
  await expect(warning).toContainText("“Keep Album” → “Keep Album (CD)”", { timeout: 30_000 });
  const item = page.getByTestId("queue-item").filter({ has: warning });
  await expect(item).toContainText("Keep Album (Vinyl)");
  await item
    .getByTestId("item-actions")
    .getByRole("button", { name: /rename 1 library album\(s\)/i })
    .click();
  await expect
    .poll(() => existsSync(join(artist(), "Keep Album (CD)")), { timeout: 30_000 })
    .toBe(true);
  await expect
    .poll(() => existsSync(join(artist(), "Keep Album (Vinyl)")), { timeout: 30_000 })
    .toBe(true);

  // Undo the run: the library copy gets its title and folder back.
  await page.goto(runUrl);
  await expect(page.getByTestId("step-final")).toContainText("succeeded", { timeout: 30_000 });
  await page.getByRole("button", { name: "Undo this run" }).click();
  await page.getByRole("button", { name: "Undo", exact: true }).click();
  await expect(page.getByTestId("undo-report")).toContainText("Undone", { timeout: 30_000 });
  await expect
    .poll(() => existsSync(join(artist(), "Keep Album (CD)")), { timeout: 30_000 })
    .toBe(false);
  expect(existsSync(join(artist(), "Keep Album"))).toBe(true);
});

test("EDITION_RENAMES_6 cancelling before the final move leaves the library copy alone", async ({
  page,
}) => {
  const runUrl = await keepBoth(page, process.env.RIFFERR_E2E_KEEP_CANCEL_INBOX ?? "", {
    "Keep Band - Cancel Album (in the library)": " (CD)",
  });
  await page.getByRole("tab", { name: /^editions 1/ }).click({ timeout: 30_000 });
  const review = page.getByTestId("edition-review");
  await expect(review).toBeVisible({ timeout: 30_000 });
  await review.getByRole("button", { name: "Apply renames" }).click();
  await expect(review).toHaveCount(0, { timeout: 30_000 });
  await page.goto(runUrl);
  await page.getByRole("button", { name: "Cancel", exact: true }).click();
  await expect(page.getByText(/cancelled/i).first()).toBeVisible({ timeout: 30_000 });
  expect(existsSync(join(artist(), "Cancel Album"))).toBe(true);
  expect(existsSync(join(artist(), "Cancel Album (CD)"))).toBe(false);
});
