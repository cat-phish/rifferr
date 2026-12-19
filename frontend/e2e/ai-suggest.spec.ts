import { expect, test } from "@playwright/test";
import { trustWorkflow } from "./trust";

test("AI_SUGGEST_12 REVIEW_ASK_5 ask a question and Ask AI on a choice card, then choose", async ({
  page,
}) => {
  await page.goto(`/auth/exchange?token=${process.env.RIFFERR_E2E_TOKEN ?? ""}`);
  await page.goto("/workflows/ai-flow?profile=main&tab=details");
  await trustWorkflow(page);
  await page.getByRole("textbox", { name: /inbox/ }).fill(process.env.RIFFERR_E2E_AI_INBOX ?? "");
  await page.getByRole("button", { name: "Start run" }).click();
  await expect(page).toHaveURL(/\/runs\/[0-9A-Z]{26}\?profile=main$/);
  const waiting = page.getByTestId("waiting-review");
  await expect(waiting).toBeVisible({ timeout: 30_000 });
  await waiting.getByRole("link").click();

  const card = page.locator('[data-testid=queue-item][data-kind="choice"]');
  await expect(card.getByTestId("choice-description")).toContainText("Fast and loud.", {
    timeout: 15_000,
  });
  await expect(page.getByRole("button", { name: "Suggest with AI for all (1)" })).toBeVisible();

  // What will be sent, before anything is.
  await card.getByRole("button", { name: "Show what will be sent" }).click();
  const preview = page.getByTestId("ai-preview");
  await expect(preview).toContainText("stub (stub-1)");
  await expect(preview).toContainText("Album data:");
  await page.keyboard.press("Escape");

  // One question first (F-REVIEW-ASK): an answer only, the choice stays as it was.
  await card.getByRole("button", { name: "Ask a question" }).click();
  await card.getByLabel(/Ask a question about this album/).fill("Which wave of punk is this?");
  await card.getByRole("button", { name: "Show what will be sent" }).last().click();
  await expect(page.getByTestId("ai-preview").last()).toContainText("Which wave of punk is this?");
  await page.keyboard.press("Escape");
  await card.getByRole("button", { name: "Ask", exact: true }).click();
  const answer = card.getByTestId("review-answer");
  await expect(answer).toContainText("second wave punk", { timeout: 15_000 });
  await expect(answer).toContainText("120 in / 40 out tokens");
  await page.reload();
  await expect(card.getByTestId("review-answer")).toContainText("second wave punk", {
    timeout: 15_000,
  });

  await card.getByRole("button", { name: "Ask AI" }).click();
  const suggestions = card.getByTestId("ai-suggestion");
  await expect(suggestions).toHaveCount(2, { timeout: 15_000 });
  await expect(suggestions.nth(0)).toContainText("Punk80%");
  const street = suggestions.nth(1);
  await expect(street).toContainText("New");
  await expect(street.getByRole("radio")).not.toBeChecked();
  await street.getByRole("radio").check();
  await card.getByRole("button", { name: "Apply" }).click();
  await expect(page.getByTestId("queue-empty")).toBeVisible({ timeout: 30_000 });
});
