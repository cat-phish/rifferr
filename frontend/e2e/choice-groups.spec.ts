import { expect, test } from "@playwright/test";

test("CHOICE_GROUPS_11 group three albums, untick one, choose a bucket, undo the run", async ({
  page,
}) => {
  await page.goto(`/auth/exchange?token=${process.env.RIFFERR_E2E_TOKEN ?? ""}`);
  await page
    .getByRole("navigation")
    .getByRole("link", { name: /^Workflows/ })
    .first()
    .click();
  await page.getByRole("main").getByRole("link", { name: "Edit workflows" }).click();
  await page.getByRole("main").getByRole("link", { name: "groups-flow" }).click();
  await page.getByRole("button", { name: "Trust this workflow" }).click();
  await page
    .getByRole("textbox", { name: /inbox/ })
    .fill(process.env.RIFFERR_E2E_GROUPS_INBOX ?? "");
  await page.getByRole("button", { name: "Start run" }).click();
  await expect(page).toHaveURL(/\/runs\/[0-9A-Z]{26}\?profile=main$/);
  const runUrl = page.url();
  const runId = /\/runs\/([0-9A-Z]{26})/.exec(runUrl)?.[1] ?? "";
  const waiting = page.getByTestId("waiting-review");
  await expect(waiting).toBeVisible({ timeout: 30_000 });
  await waiting.getByRole("link").click();

  // Three genre cards wait; group them by album artist.
  await expect(page.getByTestId("choice-review")).toHaveCount(3, { timeout: 30_000 });
  await page.getByRole("switch", { name: "Group by albumartist" }).check();
  const group = page.getByTestId("choice-group");
  await expect(group.getByTestId("choice-group-name")).toHaveText("Group Artist");
  await expect(group.getByTestId("choice-group-album")).toHaveCount(3);

  // Leave Fixture Album out; Punk is suggested for the other two.
  await group.getByRole("checkbox", { name: "Include Fixture Album" }).uncheck();
  const punk = group.getByTestId("choice-group-option").filter({ hasText: "Punk" });
  await expect(punk).toContainText("suggested");
  await expect(punk.getByRole("radio")).toBeChecked();
  await group.getByRole("button", { name: "Apply to 2 albums" }).click();

  // One card is left, and the run has two ChangeSets to undo.
  await expect(page.getByTestId("choice-group")).toHaveCount(0, { timeout: 30_000 });
  const left = page.getByTestId("choice-review");
  await expect(left).toHaveCount(1);
  await expect(left).toContainText("Fixture Album");
  await expect
    .poll(
      async () => {
        const r = await page.request.get(`/api/runs/${runId}?profile=main`);
        return ((await r.json()) as { undoable: number }).undoable;
      },
      { timeout: 30_000 },
    )
    .toBe(2);

  // Skip the last one, then undo the run: both group choices are reverted.
  await left.getByRole("button", { name: "Skip" }).click();
  await expect(page.getByTestId("choice-review")).toHaveCount(0, { timeout: 30_000 });
  await page.goto(runUrl);
  await expect(page.getByTestId("step-genre")).toContainText("succeeded", { timeout: 30_000 });
  await page.getByRole("button", { name: "Undo this run" }).click();
  await page.getByRole("button", { name: "Undo", exact: true }).click();
  await expect(page.getByTestId("undo-report")).toContainText("Undone", { timeout: 30_000 });
});
