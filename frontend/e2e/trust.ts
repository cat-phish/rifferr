import { type Locator, type Page, expect } from "@playwright/test";

/** Trust the workflow on the shown review panel. The e2e profile has an AI provider, so
 * Trust first asks about the AI review (AI-SAFETY-REVIEW-9); answer "Trust anyway". */
export async function trustWorkflow(page: Page, button?: Locator): Promise<void> {
  // The AI panel shows once the review status has loaded, so the question will follow.
  await expect(page.getByTestId("ai-review-start")).toBeVisible();
  await (button ?? page.getByRole("button", { name: "Trust this workflow" })).click();
  await page.getByRole("button", { name: "Trust anyway" }).click();
}
