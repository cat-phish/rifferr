import { rmSync, writeFileSync } from "node:fs";
import { expect, test } from "@playwright/test";
import { trustWorkflow } from "./trust";

test("LANE_RETRY_6 a failed album is retried from its step once the cause is fixed", async ({
  page,
}) => {
  const token = process.env.RIFFERR_E2E_TOKEN ?? "";
  const inbox = process.env.RIFFERR_E2E_LANES_INBOX ?? "";
  const marker = process.env.RIFFERR_E2E_RETRY_MARKER ?? "";
  writeFileSync(marker, "broken");
  await page.goto(`/auth/exchange?token=${token}`);
  await page.goto("/workflow-files?profile=main");
  await page.getByRole("main").getByRole("link", { name: "retry-flow" }).click();
  await trustWorkflow(page);
  await page.getByRole("textbox", { name: /inbox/ }).fill(inbox);
  await page.getByRole("textbox", { name: /marker/ }).fill(marker);
  await page.getByRole("button", { name: "Start run" }).click();
  await expect(page).toHaveURL(/\/runs\/[0-9A-Z]{26}\?profile=main$/);
  const runUrl = page.url();

  // "Fixture Single" fails the check; "Fixture Album" finishes.
  const lanes = page.getByTestId("lanes");
  const single = lanes.getByRole("row").filter({ hasText: "Fixture Single" });
  await expect(single).toContainText("failed", { timeout: 30_000 });
  await expect(lanes.getByRole("row").filter({ hasText: "Fixture Album" })).toContainText("done");

  // The Pipeline tab keeps it at the check, with where it is now and a Retry button.
  await page.goto("/workflows/retry-flow?profile=main&stage=check");
  const row = page.getByTestId("failed-album").filter({ hasText: "Fixture Single" });
  await expect(row).toContainText("exited with status 1");
  await expect(row.getByTestId("failed-location")).not.toHaveText("…");

  // Fix the cause, then retry from the check.
  rmSync(marker);
  await row.getByRole("button", { name: "Retry from check" }).click();
  await expect(page.getByText(/Fix the cause first/)).toBeVisible();
  await page.getByTestId("retry-confirm").click();
  await expect(row).toBeHidden({ timeout: 30_000 });

  await page.goto(runUrl);
  await expect(single).toContainText("done", { timeout: 30_000 });
  await expect(page.getByTestId("step-mark")).toContainText("succeeded");
});
