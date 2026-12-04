import { expect, test } from "@playwright/test";
import { trustWorkflow } from "./trust";

test("UNDO_STEP_9 UNDO_STEP_14 undo a choice from the header, start the album over, send a stage back", async ({
  page,
}) => {
  await page.goto(`/auth/exchange?token=${process.env.RIFFERR_E2E_TOKEN ?? ""}`);
  await page
    .getByRole("navigation")
    .getByRole("link", { name: /^Workflows/ })
    .first()
    .click();
  await page.getByRole("main").getByRole("link", { name: "Edit workflows" }).click();
  await page.getByRole("main").getByRole("link", { name: "choose-flow" }).click();
  await trustWorkflow(page);
  await page
    .getByRole("textbox", { name: /inbox/ })
    .fill(process.env.RIFFERR_E2E_CHOICES_INBOX ?? "");
  await page.getByRole("button", { name: "Start run" }).click();
  await expect(page).toHaveURL(/\/runs\/[0-9A-Z]{26}\?profile=main$/);
  const waiting = page.getByTestId("waiting-review");
  await expect(waiting).toBeVisible({ timeout: 30_000 });
  await waiting.getByRole("link").click();

  // The wrong pick: Collaboration.
  const card = page.locator('[data-testid=queue-item][data-kind="choice"]');
  await expect(card.getByTestId("choice-shown")).toContainText("A & B", { timeout: 15_000 });
  const collab = card.getByTestId("choice-option").filter({ hasText: "Collaboration" });
  await collab.getByRole("radio").check();
  await card.getByRole("button", { name: "Apply" }).click();
  await page.getByRole("tab", { name: /dates/ }).click({ timeout: 30_000 });
  await expect(card.getByTestId("choice-custom")).toBeVisible({ timeout: 30_000 });

  // Header undo: the album kind card is back, its change reverted (the suggestion holds).
  const undo = page.getByTestId("undo-last");
  await expect(undo).toContainText("Undo Collaboration", { timeout: 15_000 });
  await undo.click();
  await page.getByRole("tab", { name: /kind/ }).click({ timeout: 30_000 });
  await expect(card.getByTestId("choice-shown")).toContainText("A & B", { timeout: 30_000 });
  const split = card.getByTestId("choice-option").filter({ hasText: "Split" });
  await expect(split.getByRole("radio")).toBeChecked();
  await card.getByRole("button", { name: "Apply" }).click();

  // At the dates card, start the album over: the kind card comes back once more.
  await page.getByRole("tab", { name: /dates/ }).click({ timeout: 30_000 });
  await expect(card.getByTestId("choice-custom")).toBeVisible({ timeout: 30_000 });
  await card.getByTestId("undo-album").click();
  await page.getByTestId("undo-start-over").click();
  await page.getByTestId("undo-album-confirm").click();
  await page.getByRole("tab", { name: /kind/ }).click({ timeout: 30_000 });
  await expect(card.getByTestId("choice-shown")).toContainText("A & B", { timeout: 30_000 });

  // UNDO-STEP-14: choose again, then send everything at the dates stage back from the
  // Pipeline tab; the kind card comes back once more.
  await card.getByRole("button", { name: "Apply" }).click();
  await page.getByRole("tab", { name: /dates/ }).click({ timeout: 30_000 });
  await expect(card.getByTestId("choice-custom")).toBeVisible({ timeout: 30_000 });
  const stage = page.getByTestId("stage-undo");
  await expect(stage).toContainText("Send all 1 back", { timeout: 15_000 });
  await stage.getByTestId("undo-bulk").click();
  await page.getByTestId("undo-bulk-from-kind").click();
  await page.getByTestId("undo-bulk-confirm").click();
  await expect(page.getByTestId("undo-bulk-confirm")).toBeHidden({ timeout: 15_000 });
  await page.getByRole("tab", { name: /kind/ }).click({ timeout: 30_000 });
  await expect(card.getByTestId("choice-shown")).toContainText("A & B", { timeout: 30_000 });
});
