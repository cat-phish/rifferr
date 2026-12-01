import { type Page, expect, test } from "@playwright/test";
import { AI_STATUS_WAIT } from "./trust";

const BROKEN = `# made in the browser
name: edited
steps:
  - {id: hello, uses: no.such.step}
`;
const FIXED = `# made in the browser
name: edited
steps:
  - {id: hello, uses: shell, with: {run: [echo, hi]}}
`;

async function replaceText(page: Page, text: string): Promise<void> {
  await page.locator(".cm-content").click();
  await page.keyboard.press("ControlOrMeta+a");
  await page.keyboard.insertText(text);
}

test("WORKFLOW_EDIT_14 _10 _6 new workflow: error marker, save, trust again", async ({ page }) => {
  const token = process.env.RIFFERR_E2E_TOKEN ?? "";
  await page.goto(`/auth/exchange?token=${token}`);
  await page.goto("/workflow-files?profile=main");
  await page.getByTestId("new-workflow").click();
  await page.getByRole("textbox", { name: "File name" }).fill("edited");
  await page.getByRole("button", { name: "Open editor" }).click();
  await expect(page).toHaveURL(/\/workflow-files\/edited\/edit\?profile=main$/);
  await expect(page.getByRole("heading", { name: /New workflow edited/ })).toBeVisible();

  // An unknown step type: a gutter marker on its line, and the error listed below.
  await replaceText(page, BROKEN);
  await expect(page.getByTestId("valid")).toHaveText("invalid");
  await expect(page.locator(".cm-lint-marker-error")).toHaveCount(1);
  await expect(page.getByTestId("errors")).toContainText("no.such.step");

  // Fixed: the safety report for the text as typed shows the shell command before saving.
  await replaceText(page, FIXED);
  await expect(page.getByTestId("valid")).toHaveText("valid");
  await expect(page.locator(".cm-lint-marker-error")).toHaveCount(0);
  await expect(page.getByTestId("safety")).toContainText("[hello]");

  await page.getByTestId("save").click();
  await expect(page.getByText("Saved.")).toBeVisible();
  const review = page.getByTestId("review");
  await expect(review).toContainText("# made in the browser"); // written as typed
  // F-AI-SAFETY-REVIEW: Trust asks first; Run AI review shows what is sent, then the
  // explanation below the static report. After that, Trust doesn't ask again.
  const trust = review.getByRole("button", { name: /Trust this workflow/ });
  await expect(page.getByTestId("ai-review-start")).toBeVisible({ timeout: AI_STATUS_WAIT });
  await trust.click();
  await page.getByRole("button", { name: "Run AI review" }).click();
  await expect(page.getByTestId("ai-preview")).toContainText("<<<workflow file edited>>>");
  await page.getByTestId("ai-send").click();
  const explained = page.getByTestId("ai-review-body");
  await expect(explained).toContainText("Runs echo once per album");
  await expect(explained).toContainText("[hello]");
  await expect(review.getByTestId("safety")).toContainText("[hello]"); // still shown
  await trust.click();
  await expect(page.getByText("Trust without an AI review?")).toBeHidden();
  await expect(review).toBeHidden();

  await page.goto("/workflow-files?profile=main");
  const row = page.getByTestId("workflows").getByRole("row", { name: /edited/ });
  await expect(row).toContainText("trusted");
  await expect(row).not.toContainText("needs review");

  // WORKFLOW-EDIT-16: the same editor as the workflow page's Edit tab.
  await page.goto("/workflows/edited?profile=main");
  await page.getByTestId("edit-tab").click();
  await expect(page).toHaveURL(/tab=edit/);
  await expect(page.getByTestId("valid")).toHaveText("valid");
  await expect(page.locator(".cm-content")).toContainText("# made in the browser");
});
