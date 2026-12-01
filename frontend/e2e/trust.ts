import { type Locator, type Page, expect } from "@playwright/test";

/** Trust the workflow on the shown review panel. The e2e profile has an AI provider, so
 * Trust first asks about the AI review (AI-SAFETY-REVIEW-9); answer "Trust anyway". */
/** How long the AI review status may take to load. */
export const AI_STATUS_WAIT = 20_000;

export async function trustWorkflow(page: Page, button?: Locator): Promise<void> {
  // The AI panel shows once the review status has loaded, so the question will follow.
  // It loads after the workflow details; under the full parallel run that took over 5 s (B-117).
  await expect(page.getByTestId("ai-review-start")).toBeVisible({ timeout: AI_STATUS_WAIT });
  await (button ?? page.getByRole("button", { name: "Trust this workflow" })).click();
  await page.getByRole("button", { name: "Trust anyway" }).click();
}
