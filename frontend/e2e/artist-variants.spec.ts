import { existsSync } from "node:fs";
import { join } from "node:path";
import { expect, test } from "@playwright/test";
import { trustWorkflow } from "./trust";

test("ARTIST_VARIANTS_17 rename the library's spelling; its folder moves", async ({ page }) => {
  const library = process.env.RIFFERR_E2E_LIBRARY ?? "";
  await page.goto(`/auth/exchange?token=${process.env.RIFFERR_E2E_TOKEN ?? ""}`);
  await page
    .getByRole("navigation")
    .getByRole("link", { name: /^Workflows/ })
    .first()
    .click();
  await page.getByRole("main").getByRole("link", { name: "Edit workflows" }).click();
  await page.getByRole("main").getByRole("link", { name: "variants-flow" }).click();
  await trustWorkflow(page);
  await page
    .getByRole("textbox", { name: /inbox/ })
    .fill(process.env.RIFFERR_E2E_VARIANTS_INBOX ?? "");
  await page.getByRole("button", { name: "Start run" }).click();
  await expect(page).toHaveURL(/\/runs\/[0-9A-Z]{26}\?profile=main$/);
  const waiting = page.getByTestId("waiting-review");
  await expect(waiting).toBeVisible({ timeout: 30_000 });
  await waiting.getByRole("link").click();

  const card = page.getByTestId("choice-review").filter({ hasText: "Variant New" });
  const options = card.getByTestId("choice-option");
  await expect(options.filter({ hasText: "Use Variant & Band" })).toHaveCount(1, {
    timeout: 30_000,
  });
  await expect(options.filter({ hasText: "Different artists" })).toHaveCount(1);
  const rename = options.filter({ hasText: "Keep Variant and Band, rename 1 album(s)" });
  await expect(rename.getByTestId("variant-albums")).toContainText("Variant & Band - Variant Old");
  await expect(rename.getByTestId("variant-moves")).toContainText("Variant and Band");
  expect(existsSync(join(library, "Variant & Band", "Variant Old"))).toBe(true);

  await rename.getByRole("radio").check();
  await expect(card.getByTestId("variant-rename-warning")).toContainText(
    "Queues a rename of 1 existing library album(s) and 1 folder move(s) — runs when accepted at final.",
  );
  await card.getByRole("button", { name: "Queue rename of 1 library album(s) at final" }).click();
  await expect(card).toHaveCount(0, { timeout: 30_000 });
  await expect
    .poll(() => existsSync(join(library, "Variant and Band", "Variant Old")), {
      timeout: 30_000,
    })
    .toBe(true);
  // The old folder is pruned after the files land in the new one.
  await expect
    .poll(() => existsSync(join(library, "Variant & Band", "Variant Old")), { timeout: 10_000 })
    .toBe(false);
});
