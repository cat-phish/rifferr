import { expect, test } from "@playwright/test";
import { trustWorkflow } from "./trust";

test("IN_PLACE_9 start an in-place run and review an album already in the library", async ({
  page,
}) => {
  const token = process.env.RIFFERR_E2E_TOKEN ?? "";
  await page.goto(`/auth/exchange?token=${token}`);
  await page.goto("/workflow-files?profile=main");
  await page.getByRole("main").getByRole("link", { name: "in-place-flow" }).click();
  await trustWorkflow(page);

  // Start run from the workflow page: no Input folder, the match count instead.
  await page.goto("/workflows/in-place-flow?profile=main&tab=details");
  await expect(page.getByRole("tab", { name: "Inbox" })).toHaveCount(0);
  await page.getByTestId("start-run-open").click();
  const form = page.getByTestId("start-dialog");
  await expect(form.getByTestId("match-count")).toHaveText("1 album match.", {
    timeout: 30_000,
  });
  await expect(form.getByText("Input folder")).toHaveCount(0);
  await form.getByRole("button", { name: "Start run" }).click();

  // The album waits at the gate in the Pipeline, then the run finishes.
  await page.getByRole("tab", { name: /look/ }).click({ timeout: 30_000 });
  const gate = page.locator('[data-testid=queue-item][data-kind="gate"]');
  await expect(gate).toContainText("Look at it in place", { timeout: 30_000 });
  await expect(gate).toContainText("Preview Sessions");
  await gate.getByRole("button", { name: "Continue" }).click();
  await expect(page.getByTestId("queue-empty")).toBeVisible({ timeout: 30_000 });
});
