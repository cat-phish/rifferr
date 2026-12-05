import { expect, test } from "@playwright/test";
import { trustWorkflow } from "./trust";

test("CHOICE_MEMORY_5_9 the step starts grouped; the remembered bucket is preselected", async ({
  page,
}) => {
  await page.goto(`/auth/exchange?token=${process.env.RIFFERR_E2E_TOKEN ?? ""}`);
  await page
    .getByRole("navigation")
    .getByRole("link", { name: /^Workflows/ })
    .first()
    .click();
  await page.getByRole("main").getByRole("link", { name: "Edit workflows" }).click();
  await page.getByRole("main").getByRole("link", { name: "memory-flow" }).click();
  await trustWorkflow(page);
  await page
    .getByRole("textbox", { name: /inbox/ })
    .fill(process.env.RIFFERR_E2E_GROUPS_INBOX ?? "");
  await page.getByRole("button", { name: "Start run" }).click();
  await expect(page).toHaveURL(/\/runs\/[0-9A-Z]{26}\?profile=main$/);
  const waiting = page.getByTestId("waiting-review");
  await expect(waiting).toBeVisible({ timeout: 30_000 });
  await waiting.getByRole("link").click();

  // Grouped without touching the switch (CHOICE-MEMORY-9).
  const group = page.getByTestId("choice-group");
  await expect(group.getByTestId("choice-group-album")).toHaveCount(3, { timeout: 30_000 });
  await expect(page.getByRole("switch", { name: "Group by albumartist" })).toBeChecked();

  // Punk is current for all three (CHOICE-MEMORY-1); Rock is remembered and preselected.
  const punk = group.getByTestId("choice-group-option").filter({ hasText: "Punk" });
  await expect(punk.getByTestId("choice-current")).toHaveText("current for 3");
  const rock = group.getByTestId("choice-group-option").filter({ hasText: "Rock" });
  await expect(rock.getByTestId("choice-remembered")).toHaveText("remembered 2");
  await expect(rock.getByRole("radio")).toBeChecked();

  // Confirming the current value changes nothing and finishes the run.
  await punk.getByRole("radio").check();
  await group.getByRole("button", { name: "Apply to 3 albums" }).click();
  await expect(page.getByTestId("choice-group")).toHaveCount(0, { timeout: 30_000 });

  // The Rules page shows the counts; Punk was remembered once per album (CHOICE-MEMORY-8c).
  await page.getByRole("navigation").getByRole("link", { name: "Rules" }).click();
  const editor = page.getByTestId("rules-remember").filter({ hasText: "memory-flow.yaml" });
  await expect(editor.getByTestId("rules-used-by")).toHaveText("Used by memory-flow / genre");
  await expect(
    editor.getByRole("textbox", { name: "Count of Punk for Memory Artist" }),
  ).toHaveValue("3", { timeout: 30_000 });
  await editor.getByRole("button", { name: "Remove Rock for Memory Artist" }).click();
  await editor.getByRole("button", { name: "Save" }).click();
  await expect(editor.getByTestId("remember-row")).toHaveCount(1);
  await expect(editor.getByRole("button", { name: "Save" })).toHaveCount(0);
});
