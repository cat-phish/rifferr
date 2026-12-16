import { expect, test } from "@playwright/test";
import { trustWorkflow } from "./trust";

test("CHOICE_SCOPE_5 CHOICE_SCOPE_6 one holiday title of 12: marked, not a holiday album", async ({
  page,
}) => {
  await page.goto(`/auth/exchange?token=${process.env.RIFFERR_E2E_TOKEN ?? ""}`);
  await page
    .getByRole("navigation")
    .getByRole("link", { name: /^Workflows/ })
    .first()
    .click();
  await page.getByRole("main").getByRole("link", { name: "Edit workflows" }).click();
  await page.getByRole("main").getByRole("link", { name: "scope-flow" }).click();
  await trustWorkflow(page);
  await page
    .getByRole("textbox", { name: /inbox/ })
    .fill(process.env.RIFFERR_E2E_SCOPE_INBOX ?? "");
  await page.getByRole("button", { name: "Start run" }).click();
  await expect(page).toHaveURL(/\/runs\/[0-9A-Z]{26}\?profile=main$/);
  const runUrl = page.url();
  const runId = /\/runs\/([0-9A-Z]{26})/.exec(runUrl)?.[1] ?? "";
  const waiting = page.getByTestId("waiting-review");
  await expect(waiting).toBeVisible({ timeout: 30_000 });
  await waiting.getByRole("link").click();

  const card = page
    .locator('[data-testid=queue-item][data-kind="choice"]')
    .filter({ hasText: "Twelve Tracks" });
  await expect(card).toBeVisible({ timeout: 30_000 });
  await expect(card.getByTestId("matching-count")).toHaveText(": 1 of 12 tracks match");
  const track = card.getByTestId("matching-track");
  await expect(track).toContainText("7. Christmas Fixture");
  await expect(track.locator("mark")).toHaveText("Christmas");

  // 1 of 12 is under 50 %: "Not a holiday album" is preselected and changes nothing.
  const none = card.getByTestId("choice-option").filter({ hasText: "Not a holiday album" });
  await expect(none).toContainText("Changes nothing");
  await expect(none.getByRole("radio")).toBeChecked();
  await card.getByRole("button", { name: "Apply" }).click();
  await expect(card).toHaveCount(0, { timeout: 30_000 });
  await page.goto(runUrl);
  await expect(page.getByTestId("step-holiday")).toContainText("succeeded", { timeout: 30_000 });
  const run = await page.request.get(`/api/runs/${runId}?profile=main`);
  expect(((await run.json()) as { undoable: number }).undoable).toBe(0);
});
