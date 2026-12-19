import { type Locator, type Page, expect } from "@playwright/test";

/** Trust the workflow on the shown review panel. The e2e profile has an AI provider, so
 * Trust first asks about the AI review (AI-SAFETY-REVIEW-9); answer "Trust anyway". */
/** How long the AI review status may take to load. */
export const AI_STATUS_WAIT = 20_000;

export async function trustWorkflow(page: Page, button?: Locator): Promise<void> {
  // The AI panel shows once the review status has loaded, so the question will follow.
  // It loads after the workflow details; under the full parallel run that took over 5 s (B-117).
  // Trust is by content hash and the e2e profile is shared, so an earlier spec may already
  // have trusted this workflow: there is nothing to do then.
  // This workflow's own badge: a "trusted" badge on the Workflows list, still shown for a
  // moment after the click that opens the workflow, must not count (B-239).
  const trusted = page.getByTestId("trust-badge").filter({ hasText: /^trusted$/ });
  await expect(page.getByTestId("ai-review-start").or(trusted)).toBeVisible({
    timeout: AI_STATUS_WAIT,
  });
  if (await trusted.isVisible()) return;
  await (button ?? page.getByRole("button", { name: "Trust this workflow" })).click();
  // A click while the AI status refetches trusts at once, without the question (B-206).
  const anyway = page.getByRole("button", { name: "Trust anyway" });
  await expect(anyway.or(trusted)).toBeVisible({ timeout: AI_STATUS_WAIT });
  if (await anyway.isVisible()) await anyway.click();
}
